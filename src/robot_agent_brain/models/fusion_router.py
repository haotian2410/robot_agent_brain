"""Text-only router. One constrained, indexed decision per verbatim clause."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from ..reliability import current
from ..contracts.decomposition import SubtaskKind
from ..semantics.action_language import evidence, motion_conflict

PROMPT = (Path(__file__).with_name("prompt_templates") / "fusion_router.txt").read_text()
CODES = {"Q": SubtaskKind.SCENE_QUERY, "L": SubtaskKind.SCENE_LAYOUT,
         "E": SubtaskKind.SCENE_EDIT, "R": SubtaskKind.ROBOT_TASK}

class RouteError(ValueError):
    """No partial routing result may reach a step runner."""


UNAVAILABLE = frozenset({"router_unavailable", "router_schema_invalid",
                         "router_readout_invalid", "router_truncated"})


def _unique_fields(pairs):
    # json.loads normally lets the last duplicate win. Step IDs must be
    # one-to-one even when a backend returns malformed constrained output.
    item = dict(pairs)
    if len(item) != len(pairs):
        raise RouteError("router_alignment_invalid")
    return item


def _packet(clauses: list[str], labels_by_clause=None):
    """Constrain step numbers, never the model's choice of category.

    Numbered codes are much cheaper than one nested JSON object per step on
    CPU. Requiring 1..N *inside* the grammar catches skips and permutations
    even across the 9/10 boundary. Each label is still independently chosen.
    """
    items = {}
    for index, text in enumerate(clauses, 1):
        key = str(index)
        labels = list(evidence(text) if labels_by_clause is None else labels_by_clause[index - 1])
        items[key] = {"原句": text, "候选标签": key + labels[0] if len(labels) == 1 else labels}
    choices = "[" + "".join(CODES) + "?]"
    pattern = "^" + "".join(key + choices for key in items) + "$"
    schema = {"type": "object", "additionalProperties": False,
              "properties": {"r": {"type": "string", "pattern": pattern}}, "required": ["r"]}
    return json.dumps(items, ensure_ascii=False, separators=(",", ":")), schema


def _read_routes(raw: str, schema: dict) -> list[SubtaskKind]:
    value = json.loads(raw, object_pairs_hook=_unique_fields)
    if not isinstance(value, dict) or set(value) != {"r"} or not isinstance(value["r"], str):
        raise RouteError("router_schema_invalid")
    packed = value["r"]
    if not re.fullmatch(schema["properties"]["r"]["pattern"], packed):
        raise RouteError("router_alignment_invalid")
    if "?" in packed:
        raise RouteError("router_ambiguous")
    return [CODES[letter] for letter in packed if letter in CODES]


def protect_actions(clauses, routes):
    """A classifier is not authority to turn reads/edits into motion.

    Only reject contradictory choices. Never re-route an accepted answer.
    """
    _check_routes(clauses, routes, None)


def _check_routes(clauses, routes, cues):
    from .task_decomposition import isolated_constraint
    for i, (text, route) in enumerate(zip(clauses, routes, strict=True)):
        if route == SubtaskKind.SCENE_QUERY:
            continue  # Read-only U has no edit or motion authority.
        # D already rejects detached qualifiers in a multi-step instruction.
        # A single qualifier without a governing action cannot move anything.
        if isolated_constraint(text):
            raise RouteError("router_action_missing")
        signals = set(cues[i] if cues is not None else evidence(text))
        if signals == {"Q"}:
            raise RouteError("router_read_conflict")
        if route == SubtaskKind.ROBOT_TASK and motion_conflict(text, signals):
            raise RouteError("router_motion_conflict")
        if route == SubtaskKind.SCENE_EDIT and signals == {"R"}:
            raise RouteError("router_motion_conflict")


class DecisionRouter:
    def __init__(self, url: str, name: str, *, client=None, timeout: float = 45, weights: Path | None = None):
        address = urlsplit(url)
        if (address.scheme != 'http' or address.hostname not in {'localhost', '127.0.0.1', '::1'}
                or address.username or address.password or address.query or address.fragment):
            raise ValueError("router_requires_local_endpoint")
        self.url = url.rstrip('/')
        self.name = name
        self.client = client
        self.timeout = timeout
        self.backup = False
        self.headers = {}
        self.direct = None
        self.readout = None
        if weights is not None:
            from .route_readout import RouteReadout
            self.readout = RouteReadout(weights, name)
        self.calls = []
        self.raw = None
        self.payload = None

    def enable_direct(self, weights, *, margin=.28, domain_margin=.30):
        from .route_readout import RouteReadout, DIRECT_LABELS
        head = RouteReadout(weights, self.name, labels=DIRECT_LABELS)
        if self.readout is None or self.readout.center.size != head.center.size:
            raise ValueError("direct_router_requires_matching_embeddings")
        self.direct, self.margin, self.domain_margin = head, margin, domain_margin

    def probe(self, text: str) -> bool:
        from ..semantics.action_language import robot_arrangement
        from ..semantics.task_domain_policy import explicit_dual_arm
        if self.direct is None:
            self.calls = []
            return False
        try:
            routes = self.decide([text], probe=True)
        except RouteError as exc:
            if self.calls:
                self.calls[-1].update(route_error=str(exc), direct_candidate=False)
            attempt = current()
            if attempt and str(exc) in UNAVAILABLE:
                # The optional shortcut has already tried once. A regular
                # classification after decomposition is the second attempt.
                attempt.route_down = True
            return False
        log = self.calls[-1]
        high, second, *_ = sorted(log["scores"][0].values(), reverse=True)
        proposal = (routes == [SubtaskKind.ROBOT_TASK] and high - second >= self.domain_margin
                    and log["direct_margin"] >= self.margin)
        # The motion policy's explicit two-arm constraint vetoes a single-arm
        # shortcut even if the selected object is unique.
        log["direct_proposal"] = proposal
        accepted = proposal and not (robot_arrangement(text) or explicit_dual_arm(text))
        log.update(domain_margin=high - second, direct_candidate=accepted)
        return accepted

    def _request(self, clauses, log):
        if self.readout is not None:
            from .route_readout import HEAD, LABELS, TEMPLATE_SHA, request
            log.update(prompt_sha256=TEMPLATE_SHA, readout_sha256=self.readout.sha,
                       schema_sha256=hashlib.sha256(json.dumps([HEAD, LABELS]).encode()).hexdigest())
            try:
                return "/embeddings", request(self.name, clauses), None, None
            except ValueError as exc:
                raise RouteError("invalid_routing_input") from exc
        cues = [tuple(evidence(text)) for text in clauses]
        content, schema = _packet(clauses, cues)
        instruction = PROMPT.strip()
        body = {"model": self.name, "temperature": 0, "seed": 42, "stream": False,
                "max_tokens": 30 + 9 * len(clauses), "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "system", "content": instruction},
                             {"role": "user", "content": content}],
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": "routes", "strict": True, "schema": schema}}}
        log.update(prompt_sha256=hashlib.sha256(instruction.encode()).hexdigest(),
                   schema_sha256=hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest())
        return "/chat/completions", body, schema, cues

    def _decode(self, obj, log, count, schema, *, probe=False):
        if self.readout is not None:
            # Raw vectors belong to the optional diagnostics file, not the
            # session database. Only keep the four scores and final routes.
            self.raw = json.dumps(obj, separators=(",", ":"))
            log["usage"] = {**(obj.get("usage") or {}), "completion_tokens": 0}
            try:
                return self.readout.decide(obj, count, log, direct=self.direct if probe else None)
            except RouteError:
                raise
            except (ValueError, OverflowError) as exc:
                raise RouteError("router_readout_invalid") from exc
        choice = obj["choices"][0]
        self.raw = log["raw"] = choice["message"]["content"]
        if choice["finish_reason"] != "stop" or obj.get("truncated") or choice.get("truncated"):
            raise RouteError("router_truncated")
        return _read_routes(self.raw, schema)

    def decide(self, clauses: list[str], *, enforce_policy=True, probe=False) -> list[SubtaskKind]:
        self.calls, self.raw, self.payload = [], None, None
        if not clauses or not all(type(s) is str and s.strip() for s in clauses):
            raise RouteError("invalid_routing_input")
        start = perf_counter()
        log = {"stage": "direct_router" if probe else "decision_router", "model": self.name, "status": "failed",
               "request_id": uuid4().hex, "clauses": list(clauses)}
        path, body, schema, cues = self._request(clauses, log)
        self.calls.append(log)
        self.payload = body
        limit = min(2, self.timeout) if probe else self.timeout
        attempt = current()
        if attempt:
            if self.backup:
                log["degraded"] = True
                limit = min(limit, attempt.settings.model_timeout)
                attempt.advance("fallback", timeout=limit + 1)
            else:
                limit = min(limit, attempt.settings.router_timeout)
                attempt.advance("routing", timeout=limit + 1)
        client = self.client or httpx.Client(trust_env=False)
        try:
            res = client.post(self.url + path, json=body, timeout=limit,
                              headers={**self.headers, "X-Request-ID": log["request_id"]})
            res.raise_for_status()
            obj = res.json()
            log.update(usage=obj.get("usage"), server_timings=obj.get("timings"))
            result = self._decode(obj, log, len(clauses), schema, probe=probe)
            if not probe and getattr(self, "robot_layouts", False):
                from ..semantics.action_language import robot_arrangement
                log["model_routes"] = [r.value for r in result]
                result = [SubtaskKind.ROBOT_TASK if robot_arrangement(text) else r
                          for text, r in zip(clauses, result, strict=True)]
            log.update(status="succeeded", routes=[r.value for r in result])
            if enforce_policy:
                _check_routes(clauses, result, cues)
                log["guard_status"] = "passed"
            return result
        except httpx.HTTPError as exc:
            raise RouteError("router_unavailable") from exc
        except (TypeError, KeyError, IndexError, AttributeError, json.JSONDecodeError) as exc:
            raise RouteError("router_schema_invalid") from exc
        finally:
            log["latency_s"] = perf_counter() - start
            if self.client is None:
                client.close()
            if attempt:
                # The short JEV timeout must never be inherited by a slow
                # geometry check, catalog lookup or subsequent planner.
                attempt.advance("planning")
