"""One model/manifest transaction. No state here outlives an AgentService request."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field

import httpx

from ..context_v3.manifest import direct
from ..semantic_context import ACTIVE, VISUAL
from ..web.protocol import digest
from . import (
    candidates,
    choices,
    evidence,
    inheritance,
    lifecycle,
    projection,
    revision,
)
from .constraints import ISSUES, UnverifiedEdit, verify_constraints
from .edit_fields import Ledger
from .engine import Engine, trial
from .geometry import CURRENT, use_ledger
from .parser import Abstain
from .util import ms

# Only definitive binding or capability failures are final here. All other
# declines happen on a private scene, before acquiring a write lease.
_FINAL = frozenset(
    {
        "grounding_missing",
        "scene_edit_layout_collision",
        "scene_edit_workspace_exceeded",
        "scene_edit_property_unsupported",
        "capability_recolor_unsupported",
        "scene_edit_transform_collision",
        "asset_not_found",
        "asset_catalog_key_invalid",
        "scene_edit_properties_unsupported",
        "scene_object_ids_exhausted",
        "scene_edit_on_reference_not_support",
    }
)


@contextmanager
def request_scope(engine, service, record, mode):
    if not engine:
        yield None
        return
    frame = Frame(engine, service, record)
    visual = VISUAL.set(frame)
    try:
        if mode != "sim_truth":
            yield frame
            return
        token = ACTIVE.set(frame)
        try:
            with use_ledger(
                Ledger(record["payload"]["command"], engine.names, frame.trace)
            ):
                yield frame
        finally:
            ACTIVE.reset(token)
    finally:
        VISUAL.reset(visual)


@dataclass
class Frame:
    engine: Engine
    service: object
    record: dict
    trace: dict = field(default_factory=lambda: {"lane": "full", "attempts": 0})
    details: dict = field(default_factory=dict)
    revisions: dict = field(default_factory=dict)
    roles: dict = field(default_factory=dict)
    choice: dict = field(default_factory=dict)
    enabled: bool = True
    authorizing: bool = False
    expected_id: int | None = None
    previous: dict | None = None
    last_edit: dict | None = None
    missing: str | None = None
    missing_action: str | None = None
    retry: bool = False
    retry_grant: bool = False
    revision: tuple | None = None
    edit49: object = None
    display_choice: dict | None = None
    selection: object = None
    selection_evidence: tuple | None = None
    withdraw: bool = False
    fence: object = None
    session: object = None

    @property
    def owner(self):
        return self.record["session"]

    @property
    def scene(self):
        return self.record["payload"]["scene"]

    def lookup(self, key=None):
        fetched = self.service.tasks.preceding_semantics(
            self.owner, self.record["id"], key
        )
        if not fetched:
            return None
        task, receipt = fetched
        result = task["result"]
        if (
            not result
            or receipt.get("version") != 1
            or receipt.get("catalog") != self.engine.names.revision
            or receipt.get("after_digest") != digest(self.scene)
            or receipt.get("request") != task["request_key"]
            or task["session"] != self.owner
            or not task["terminal"]
            or bool(result.get("executed"))
            or receipt.get("outcome") != result.get("outcome")
        ):
            return None
        before = task["payload"].get("scene")
        if not before or digest(before) != receipt.get("before_digest"):
            return None
        writes = result.get("commitReceipts") or []
        if receipt.get("commits"):
            if (
                result.get("outcome") != "scene_updated"
                or len(writes) != 1
                or writes[0].get("status") != "committed"
                or writes[0].get("sceneDigest") != receipt["after_digest"]
            ):
                return None
        elif writes or before != self.scene:
            return None
        error = result.get("error")
        return dict(
            receipt,
            session=self.owner,
            before=before,
            after=self.scene,
            code=error.get("code") if isinstance(error, dict) else None,
        )

    def project(self, view, session, request):
        self.session = session
        if view.owner != self.owner:
            raise ValueError("context_reference_conflict")
        if not view.fresh and not request.new_task:
            prior = self.lookup() or {}
            self.previous = prior.get("dialogue48")
            if (
                len(view.pending) == 1
                and prior.get("commits") == 0
                and prior.get("outcome") == "clarification_required"
            ):
                self.details["pending_reason"] = prior.get("code")
            self.last_edit = prior if prior.get("commits") == 1 else None
            view = projection.expand_created(view, session, self)
            view = choices.project(view, self)
            view = candidates.explicit_choice(view, session, self)
            CURRENT.get().evidence_ids = tuple(
                dict.fromkeys(
                    n
                    for alias, ref in view.pointers.items()
                    if alias not in view.candidates
                    and ref.scene_id == request.scene["scene_id"]
                    for n in ref.ids
                )
            )
        return view

    def read(self, provider, view):
        self.authorizing = True
        decision = lifecycle.single(
            provider,
            view,
            history=self.session.conversation_memory.recent_turns,
            revisions=self.revisions,
            catalog=self.session.pipeline.asset_catalog,
        )
        return decision

    def compile(self, view, manifest):
        return revision.compile_plan(view, manifest, revisions=self.revisions)

    def attempt(self, service, session, request, view):
        log = self.trace
        log["attempts"] += 1
        if log["attempts"] != 1:
            return None
        ctx = session.fusion_context
        stats = ctx["direct_router"] = {
            "outcome": "standard",
            "head": "v4.11",
            "extra_u": 0,
        }
        skip = direct.skip_reason(session, request, view)
        if skip:
            log.update(reason=skip)
            stats.update(reason=skip)
            return None
        scene = service.validate_scene(request.scene, session)
        if digest(scene) != request.sceneDigest or (
            session.scene and digest(session.scene) != request.sceneDigest
        ):
            raise ValueError("scene_version_conflict")
        start = time.perf_counter()
        text = view.current
        try:
            gate, tokens = self.engine.parse(text, log)
            lane = gate["lane"]
            run = trial(session, request, view, gate["domain"])
            op = gate["operation"]
            if lane == "edit":
                turn, fence, _ = self.engine.binder.edit(
                    text, op, tokens, scene, log, session.next_scene_object_id
                )
                run.audit(run.program.actions[0], turn)
                self.fence = fence
                proposal = {"direct_turn": turn}
            elif lane == "robot":
                proposal = self.engine.robot(session, scene, run, op, text, tokens, log)
            else:
                raise Abstain("domain_not_fast")
            stats.update(
                outcome="direct_preview" if "visual_plan" in proposal else "direct",
                skill=op,
            )
            log.update(lane=lane, operation=op)
            ctx.update(proposal, cd_requested=False)
            return run
        except (ValueError, LookupError, Abstain, httpx.HTTPError) as exc:
            reason = (
                getattr(exc, "code", None)
                or str(exc).partition(":")[0].strip()[:90]
                or type(exc).__name__
            )
            log.update(reason=reason, detail=str(exc)[:320])
            stats.update(
                reason=reason if reason.isidentifier() else "invalid_direct_plan"
            )
            CURRENT.get().passed_plan = None
            if reason in _FINAL:
                log["lane"] = "diagnostic"
                stats["outcome"] = "diagnostic"
                if isinstance(exc, ValueError):
                    raise
                raise ValueError(reason) from exc
            stats.update(outcome="fallback")
            return None
        finally:
            log["preflight_ms"] = ms(start)
            stats["preflight_s"] = round(log["preflight_ms"] / 1000, 5)

    route: str | None = None

    def begin_segment(self, segment, count):
        self.route = segment.parts[0].route
        if count > 1:
            # The editor and its pre-commit check see only the active clause.
            # request_scope restores the previous ContextVar even on cancellation.
            ledger = Ledger(segment.step.instruction, self.engine.names, self.trace)
            ledger.evidence_ids = CURRENT.get().evidence_ids
            CURRENT.set(ledger)

    def denial(self):
        return {"reply": "请补充需要修改的对象和条件。"}

    def precommit(self, before, after, kind):
        if kind not in ("scene_edit", "scene_layout"):
            return
        # Local evidence is checked after the lease and expected digest, but
        # strictly before committing. Do not quarantine an unchanged scene on
        # a semantic veto. Keep the unknown-write fence for transport errors.
        from ..errors import SceneCommitRejected

        try:
            self.check_effect(before, after, kind)
        except ValueError as error:
            code = str(error)
            if code in ISSUES:
                raise UnverifiedEdit(
                    code, self.record.get("response_language")
                ) from error
            raise SceneCommitRejected(code) from error

    def check_effect(self, before, after, kind):
        self.engine.binder.colors.publication(before, after)
        # The platform also uses "scene_edit" for layout/robot snapshots.
        # A preceding edit in a mixed instruction never authorizes those effects.
        if kind != "scene_edit" or self.route != "scene_edit":
            return
        if self.fence:
            self.fence(before, after)
            if not self.fence.verified:
                raise ValueError("unconfirmed_target")
        row = {"before": before, "after": after, "commits": 1}
        ledger = CURRENT.get()
        if ledger and ledger.passed_plan:
            if ledger.others or ledger.exclusions:
                self.trace["prior_object_grants"] = ledger.evidence_ids
            metric = ledger.metrics.metric
            if metric.point or metric.length or metric.touching:
                self.trace["placement_evidence"] = asdict(metric)
            if not self.fence or any(c.key.startswith("#") for c in ledger.colors):
                issue = verify_constraints(ledger, self.engine.binder, row)
                if issue:
                    self.trace["blocked_by_evidence"] = issue
                    raise ValueError(issue)
        denied = inheritance.check_scope(row, self)
        if denied:
            raise ValueError(denied["error"]["code"])

    def finish(self, result, session, platform, uncertain):
        # This is optional evidence. A logging or receipt failure cannot erase
        # the authoritative R1 task outcome (especially after a committed CAS).
        if (
            uncertain
            or self.session is not session
            or not session
            or result.get("executed")
        ):
            return None
        writes = result.get("commitReceipts") or []
        if len(writes) > 1:
            return None
        after = session.scene.raw_document() if session.scene else self.scene
        if writes:
            if (
                writes[0].get("status") != "committed"
                or result.get("outcome") != "scene_updated"
                or writes[0].get("sceneDigest") != digest(after)
            ):
                return None
        elif getattr(platform, "write_attempted", False) or digest(after) != digest(
            self.scene
        ):
            return None
        row = {
            "before": self.scene,
            "after": after,
            "request": self.record["request_key"],
            "session": self.owner,
            "text": self.record["payload"]["command"],
            "commits": len(writes),
            "result": result,
        }
        choices.attach(row, self)
        evidence.stamp(row, self)
        metadata = {
            k: row[k]
            for k in ("catalog_offer", "dialogue48", "commits", "request")
            if k in row
        }
        metadata.update(
            version=1,
            catalog=self.engine.names.revision,
            before_digest=digest(self.scene),
            after_digest=digest(after),
            outcome=result.get("outcome"),
        )
        return json.dumps(metadata, ensure_ascii=False, allow_nan=False)

    def record_result(self, result, session, platform, uncertain):
        from ..web.gateway import durable_json
        from ..web.replies import diagnose

        info = {
            k: self.trace[k]
            for k in (
                "lane",
                "reason",
                "operation",
                "attempts",
                "preflight_ms",
                "stanza_ms",
                "semantic_ms",
                "slot_ms",
                "binding_ms",
                "preview_ms",
            )
            if k in self.trace
        }
        gate = self.trace.get("gate") or {}
        info.update(
            version="4.11",
            embedding_calls=gate.get("embedding_calls", 0),
            jev_ms=gate.get("jev_ms"),
        )
        result.setdefault("metrics", {})["semantic_profile"] = info
        try:
            path = (
                self.service.output
                / self.owner
                / "semantic"
                / f"{self.record['id']}.json"
            )
            durable_json(
                path, {"profile": info, "trace": self.trace, "context": self.details}
            )
        except Exception as exc:  # noqa: BLE001 - diagnostics cannot change a committed outcome
            diagnose(self.service.output, self.record["id"], "semantic_trace", exc)
        try:
            return self.finish(result, session, platform, uncertain)
        except Exception as exc:  # noqa: BLE001 - diagnostics cannot change a committed outcome
            diagnose(self.service.output, self.record["id"], "semantic_receipt", exc)
            return None
