"""Three readouts of exactly one embedding. The selected domain is exclusive."""

import time
import httpx
from types import SimpleNamespace
from paths46 import B, C, EMBED, MODEL, LABELS_EDIT, ms
from robot_agent_brain.models.route_readout import RouteReadout, request, features
from robot_agent_brain.v4.task_head import TASK_LABELS, classify
from robot_agent_brain.context_v3.manifest import entry, direct
from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.runtime import Run
from grounding.fast.policy import decide, DOMAIN_MIN, TASK_MIN


def trial(session, request, view, domain):
    # Insert just one independent, unchanged quote into the normal V3.1 ledger.
    if domain not in ("scene_edit", "robot_task"):
        raise ValueError("not a shortcut")
    decision = decode({"intent": "new_task", "steps": [{"id": "n1", "quote": view.current}]}, view)
    run = Run(view, submitted_digest=request.sceneDigest, decision=decision)

    def routed(steps):
        if steps != [view.current]:
            raise ValueError("nonindependent_step")
        return [domain]

    entry.compile_run(session, run, SimpleNamespace(decide_routes=routed))
    (part,) = run.program.actions
    if part.route != domain or part.depends_on or part.grants or part.instruction != view.current:
        raise ValueError("direct_requires_original_clause")
    return run


class Heads:
    def __init__(self, domain=None):
        self.domain = RouteReadout(domain or C / "domain-paired.npz", MODEL)
        self.edit = RouteReadout(C / "edit.npz", MODEL, labels=LABELS_EDIT)
        self.robot = RouteReadout(B / "heads/truth.npz", MODEL, labels=TASK_LABELS)
        self.baseline = RouteReadout(B / "heads/domain.npz", MODEL)
        self.client = httpx.Client(trust_env=False, timeout=15)

    def vector(self, text):
        resp = (
            self.client.post(EMBED + "/embeddings", json=request(MODEL, [text])).raise_for_status().json()
        )
        return features(resp, MODEL, 1)

    def read(self, text, x, *, old=False):
        domain = self.baseline if old else self.domain
        scores_domain = domain.scores(x)
        raw = classify(
            x, self.robot, TASK_MIN, SimpleNamespace(scores=lambda _: scores_domain), DOMAIN_MIN
        )[0]
        raw["domain_scores"] = dict(zip(domain.labels, scores_domain[0].tolist(), strict=True))
        if old:
            return decide(raw, text, False)
        scores = dict(zip(LABELS_EDIT, self.edit.scores(x)[0].tolist(), strict=True))
        top, second, *_ = sorted(scores, key=scores.get, reverse=True)
        gap = scores[top] - scores[second]
        raw.update(
            edit_top=top,
            edit_margin=gap,
            edit_scores=scores,
            lane="full",
            operation=None,
            reason="domain_not_fast",
        )
        if raw["domain"] == "scene_edit":
            raw["reason"] = "edit_uncertain"
            if (
                top != "standard"
                and raw["domain_margin"] >= 0.18
                and gap >= (0.25 if top == "remove" else 0.14)
            ):
                raw.update(operation=top, lane="edit", reason=None)
        elif raw["domain"] == "robot_task":
            raw = decide(raw, text, False)
            if raw["authorized"] != "standard":
                raw.update(lane="robot", operation=raw["authorized"], reason=None)
            else:
                raw["reason"] = raw.get("guard") or "robot_uncertain"
        return raw

    def __call__(self, text, *, mode="sim_truth"):
        if mode != "sim_truth":
            raise ValueError("sim_truth_only")
        start = time.perf_counter()
        x = self.vector(text)
        elapsed = ms(start)
        row = self.read(text, x)
        row.update(embedding_calls=1, embedding_ms=elapsed, jev_ms=ms(start))
        return row


def gate_reason(session, req, view):
    if getattr(req, "runtime_mode", None) not in (None, "sim_truth"):
        raise ValueError("sim_truth_only")
    return direct.skip_reason(session, req, view)


class SkipCD:
    """B. Use the real domain decision, preserving U-Edit and its guards."""

    def __init__(self, heads):
        self.heads = heads
        self.trace = {}

    def __call__(self, service, session, request, view):
        self.trace = {"lane": "full", "reason": gate_reason(session, request, view)}
        if self.trace["reason"]:
            return
        g = self.heads(view.current)
        self.trace["gate"] = g
        if g["domain"] != "scene_edit" or g["domain_margin"] < 0.18:
            self.trace["reason"] = "domain_not_edit"
            return
        run = trial(session, request, view, "scene_edit")
        session.fusion_context.update(cd_requested=False)
        self.trace["lane"] = "U-Edit"
        return run
