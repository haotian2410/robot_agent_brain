"""Worker-local classifiers, lexical resources and single-operation preflight.

Readouts share one vector of the current utterance. Parsing has no write
authority. Candidates enter the same manifest, segment and commit pipeline as
the normal model. Nothing here can call the control port.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from pathlib import Path
from types import SimpleNamespace

import httpx

from .. import reliability
from ..context_v3.manifest import direct, entry
from ..context_v3.manifest.diff import decode
from ..context_v3.manifest.runtime import Run
from ..models.route_readout import RouteReadout, features
from ..scene.colors import HEX_TO_NAME, instance_color_evidence
from ..scene.component_access import SceneIndex
from ..scene.scene_graph import world_transform
from ..v4.catalog import TaskSkillCatalog
from ..v4.light import normalize
from ..v4.light_truth import as_turn, object_table
from ..v4.task_head import TASK_LABELS, classify, embedding_request, template_sha
from .authorization import DOMAIN_MIN, TASK_MIN, decide
from .checks import CameraSlots, TruthSlots
from .edits import MoveBinder
from .parser import Abstain, StanzaSlots, _norm
from .placement_slots import _table, _verify
from .proximity import resolve
from .util import digest, ms
from .words import Names

EDIT_LABELS = ("add", "remove", "update_properties", "move", "standard")


def trial(session, request, view, domain):
    # Insert just one independent, unchanged quote into the normal V3.1 ledger.
    if domain not in ("scene_edit", "robot_task"):
        raise ValueError("not a shortcut")
    decision = decode(
        {"intent": "new_task", "steps": [{"id": "n1", "quote": view.current}]}, view
    )
    run = Run(view, submitted_digest=request.sceneDigest, decision=decision)

    def routed(steps):
        if steps != [view.current]:
            raise ValueError("nonindependent_step")
        return [domain]

    entry.compile_run(session, run, SimpleNamespace(decide_routes=routed))
    (part,) = run.program.actions
    if (
        part.route != domain
        or part.depends_on
        or part.grants
        or part.instruction != view.current
    ):
        raise ValueError("direct_requires_original_clause")
    return run


class Heads:
    def __init__(self, config):
        root = Path(config.semantic_bundle)
        self.model = config.fusion_router_model
        self.endpoint = config.fusion_router_url.rstrip("/") + "/embeddings"
        self.domain = RouteReadout(root / "domain.npz", self.model)
        self.edit = RouteReadout(root / "edit.npz", self.model, labels=EDIT_LABELS)
        self.robot = RouteReadout(root / "robot.npz", self.model, labels=TASK_LABELS)
        self.camera = RouteReadout(
            root / "vision.npz",
            self.model,
            labels=TASK_LABELS,
            template_sha=template_sha(True),
        )
        self.timeout = config.reliability.router_timeout
        self.client = httpx.Client(trust_env=False, timeout=self.timeout)

    def classify(self, text, visual):
        started = time.perf_counter()
        response = self.client.post(
            self.endpoint, json=embedding_request(self.model, [text], visual)
        )
        matrix = features(response.raise_for_status().json(), self.model, 1)
        took = ms(started)
        if visual:
            result = decide(classify(matrix, self.camera, TASK_MIN)[0], text, True)
            if result["authorized"] == "standard":
                result.update(
                    lane="full", reason=result.get("guard") or "robot_uncertain"
                )
            else:
                result.update(lane="robot", operation=result["authorized"])
        else:
            result = self.read(text, matrix)
        result.update(embedding_calls=1, embedding_ms=took, jev_ms=ms(started))
        return result

    def read(self, text, x):
        dom = self.domain.scores(x)
        raw = classify(
            x, self.robot, TASK_MIN, SimpleNamespace(scores=lambda _: dom), DOMAIN_MIN
        )[0]
        scores = dict(
            zip(self.edit.labels, self.edit.scores(x)[0].tolist(), strict=True)
        )
        top, second, *_ = sorted(scores, key=scores.get, reverse=True)
        gap = scores[top] - scores[second]
        raw.update(
            domain_scores=dict(zip(self.domain.labels, dom[0].tolist(), strict=True)),
            edit_top=top,
            edit_margin=gap,
            edit_scores=scores,
            lane="full",
            operation=None,
            reason="domain_not_fast",
        )
        if raw["domain"] == "scene_edit":
            raw.update(reason="edit_uncertain")
            if (
                top != "standard"
                and raw["domain_margin"] >= 0.18
                and gap >= (0.25 if top == "remove" else 0.14)
            ):
                raw.update(lane="edit", operation=top, reason=None)
        elif raw["domain"] == "robot_task":
            raw = decide(raw, text, False)
            if raw["authorized"] != "standard":
                raw.update(lane="robot", operation=raw["authorized"], reason=None)
            else:
                raw.update(reason=raw.get("guard") or "robot_uncertain")
        return raw


class Engine:
    def __init__(self, app):
        self.names = Names(app.pipeline.asset_catalog)
        self.binder = MoveBinder(app, self.names)
        self.parser = StanzaSlots(app.config.semantic_bundle)
        self.heads = Heads(app.config)
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="brain-jev")

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.heads.client.close()

    def parse(self, text, trace, *, visual=False):
        started = time.perf_counter()
        if not text.strip() or len(text) > 256:
            raise Abstain("length_limit")
        # Each call gets its own UD trace. The heavy, read-only pipelines
        # belong to the worker. A timed-out probe retires this worker.
        worker = copy(self.parser)
        worker.trace = {}

        def read():
            t = time.perf_counter()
            return worker.parse(_norm(text.strip())), t, ms(t)

        from contextvars import copy_context

        context = copy_context()
        future = self.pool.submit(
            context.run,
            reliability.optional_probe,
            "jev",
            self.heads.classify,
            text,
            visual,
            timeout=self.heads.timeout,
        )
        try:
            parsed = reliability.optional_probe("stanza", read)
        finally:
            gate = future.result()
            trace.update(gate=gate or {}, semantic_ms=ms(started))
        if not parsed:
            raise Abstain("parser_unavailable")
        # A failed classification does not erase the current parse. A later
        # history proposal still has to respect a non-unique named operand.
        trace.update(stanza_ms=parsed[2], ud=worker.trace)
        if not gate:
            raise Abstain("jev_unavailable")
        if gate["lane"] == "full":
            raise Abstain(gate["reason"])
        return gate, parsed[0]

    def ground(self, task, text, tokens, obs, arms, trace, *, visual=False):
        started = time.perf_counter()
        parser = (CameraSlots if visual else TruthSlots).from_resources(self.parser)
        parser.configure(visual, obs if visual else None)
        parser.trace = {"tokens": [vars(w) for w in tokens]}
        try:
            params = parser._ground(
                task, _norm(text.strip()), tokens, obs["objects"], arms
            )
            if params.get("m") == "visual":
                params["desc"] = text
            trace["parameters"] = params
            return params
        finally:
            trace["robot_slots"] = parser.trace
            trace["slot_ms"] = ms(started)
            trace["semantic_ms"] += trace["slot_ms"]

    def robot(self, session, scene, run, task, text, tokens, trace):
        if not scene.objects:
            raise Abstain("platform_required")
        obs, ids, arms = _table(self, scene)
        if not 1 <= arms <= 2:
            raise Abstain("unsupported_platform")
        params = self.ground(task, text, tokens, obs, arms, trace)
        values = resolve(params, obs["objects"], text, truth=True)
        plan = normalize(values, task, obs["objects"], arms, text)
        turn, bound = as_turn(text, plan, obs["objects"], ids, arms)
        for entity, role in zip(
            turn.task_intent.entities, TaskSkillCatalog.by_name[task].roles, strict=True
        ):
            identifier = bound["skills"][0][role]
            if identifier != ids[entity.view_index + 1]:
                raise Abstain("identity_mismatch")
            entity.scene_object_ids = [identifier]
        skill = direct.expected_skill(turn)
        run.audit(run.program.actions[0], turn)
        trace["bound"] = bound
        if plan["skills"][0].get("relation") == "visual_placement":
            return {"visual_plan": bound}
        command = direct._preview(session, scene, turn, skill)
        _verify(command, bound)
        trace["signature"] = command
        return {"direct_turn": turn, "direct_signature": command}

    def scene_table(self, scene):
        rows, mapping, arms = object_table(scene)
        index = SceneIndex(scene)
        normalized = []
        facts = self.binder.editor._facts(self.binder.defaults)

        def rect(key):
            return facts.bounds(
                facts.asset(index.object(key), scene), world_transform(scene, key)
            )

        support = self.binder.editor._default_surface_id(scene, self.binder.defaults)
        lo, hi = rect(support)

        def project(k, x):
            # Same view convention as V4.5. Derived from world bounds, not a camera projection.
            return round(1000 * (x - lo[k]) / (hi[k] - lo[k]), 3)

        for row in rows:
            key = mapping[row["id"]]
            asset = next(
                (
                    a
                    for a in self.names.by_key.values()
                    if a.metadata_ref == index.metadata_ref(key)
                ),
                None,
            )
            info = instance_color_evidence(index, index.object(key), self.binder.assets)
            item = dict(row)
            item.update(
                kind=row["name"],
                label=getattr(asset, "display_name_chinese", None) or row["name"],
                aliases=list(getattr(asset, "aliases", ()) or []),
            )
            if info and len(info[0]) == 1:
                item["color"] = HEX_TO_NAME.get(info[0][0], info[0][0])
            item["position"] = list(world_transform(scene, key).position)
            minimum, maximum = rect(key)
            item["bbox_2d"] = [
                project(i, b[i]) for b in (minimum, maximum) for i in range(2)
            ]
            if key == support:
                item["aliases"] += ["table", "桌子", "桌面", "tabletop"]
            normalized.append(item)
        return (
            {
                "objects": normalized,
                "observation_id": "truth-" + digest(scene.raw_document())[:24],
            },
            mapping,
            arms,
        )
