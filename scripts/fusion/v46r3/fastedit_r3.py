"""Sim-truth experiment: independent readout for move, existing robot action path."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from time import perf_counter
import math

from edit46 import Fence
from fastedit_r2 import ObjectBinder
from geometry_r3 import CURRENT, ExperimentEditor, use_ledger, GeometryCheck, mid, box
from paths46 import ROOT, MODEL, ms, digest, read
from route46 import Heads, RouteReadout, classify, TASK_MIN, DOMAIN_MIN, decide
from roles_r3 import Abstain, Ledger
from runtime46 import Engine
from robot_agent_brain.context_v3.edit_authority import check_effects
from robot_agent_brain.contracts.turn import BrainTurn, SceneEditPlan
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.colors import instance_color_evidence

EDIT_LABELS = ("add", "remove", "update_properties", "move", "standard")


class EditHeads(Heads):
    def __init__(self):
        super().__init__()
        path = ROOT / "round3/training/edit.npz"
        if digest(path.read_bytes()) != read(path.with_suffix(".json"))["sha256"]:
            raise ValueError("changed_edit_weights")
        self.edit = RouteReadout(path, MODEL, labels=EDIT_LABELS)

    def read(self, text, x, *, old=False):
        if old:
            return super().read(text, x, old=True)
        dom = self.domain.scores(x)
        raw = classify(x, self.robot, TASK_MIN, SimpleNamespace(scores=lambda _: dom), DOMAIN_MIN)[0]
        scores = dict(zip(self.edit.labels, self.edit.scores(x)[0].tolist(), strict=True))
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


def entity(role, n, asset):
    return dict(entity_id=role, category="object", semantic_name=asset.name, scene_object_ids=[n])


def revise(turn, trace, op):
    data = turn.scene_edit.model_dump(mode="json", exclude_none=True)
    data["operations"] = [op]
    plan = SceneEditPlan.model_validate(data)
    trace["plan"] = plan.model_dump(mode="json", exclude_none=True)
    return turn.model_copy(update={"scene_edit": plan})


class MoveBinder(ObjectBinder):
    def __init__(self, app, names):
        ExperimentEditor.install(app)
        super().__init__(app, names)

    def table_support(self, sc, index, item):
        key = item.object_id_in_scene
        table = self.editor._default_surface_id(sc, self.defaults)
        return (
            getattr(index.semantic(key), "support", None) == table
            or self.editor._facts(self.defaults).infer_support(item, sc) == table
        )

    def bind(self, sc, index, role, reference=None, relation=None):
        if relation not in {"nearest", "farthest"}:
            return super().bind(sc, index, role, reference, relation)
        if reference is None or role.selection:
            raise Abstain("incomplete_comparison")
        allowed = {a.metadata_ref: a for a in self.names.options(role.name)}
        origin = mid(box(self, sc, index, reference))[:2]
        ranks = []
        for obj in index.semantic_objects():
            n = obj.object_id_in_scene
            asset = allowed.get(index.metadata_ref(n))
            if n == reference or asset is None or index.metadata_type(n) != "model":
                continue
            if self.assets.resolve(asset.metadata_ref, "model").is_table:
                continue
            if role.table and not self.table_support(sc, index, obj):
                continue
            if role.color:
                colors = instance_color_evidence(index, obj, self.assets)
                if not colors:
                    raise Abstain("unknown_color_evidence")
                if not any(c[: len(role.color)] == role.color for c in colors[0]):
                    continue
            distance = math.dist(origin, mid(box(self, sc, index, n))[:2])
            ranks.append((distance, n, asset))
        ranks.sort(reverse=relation == "farthest")
        if not ranks or len(ranks) > 1 and abs(ranks[0][0] - ranks[1][0]) < 1e-5:
            raise Abstain("no_unique_rank")
        return ranks[0][1:]

    def compile(self, s, text, scene, trace):
        if s.operation == "move":
            return self.motion(s, text, scene, trace)
        if s.selection_reference:
            s = replace(s, relation=s.selection_reference)
        sc, turn, fence = super().compile(s, text, scene, trace)
        if s.operation != "add":
            return sc, turn, fence
        if s.metric.length or s.metric.touching:
            op = turn.scene_edit.operations[0].model_dump(mode="json", exclude_none=True)
            if s.metric.length:
                op["placement_goal"]["offset"] = s.metric.offset(text).model_dump(mode="json")
            else:
                op["placement_hint"] = "touching"
            turn = revise(turn, trace, op)
        return sc, turn, GeometryCheck(self, fence, s)

    def motion(self, s, text, sc, trace):
        start = perf_counter()
        if not sc or not sc.objects:
            raise Abstain("grounding_missing")
        idx = SceneIndex(sc)
        n, model = self.bind(sc, idx, s.target)
        # A supported, free-standing model can move. Leave parent transforms,
        # child objects, loads on top and unconfirmed supports to full planning.
        if getattr(idx.transform(n), "parent", None) is not None or not self.table_support(
            sc, idx, idx.object(n)
        ):
            raise Abstain("not_free_on_table")
        for other in sc.objects:
            k = other.object_id_in_scene
            if k == n:
                continue
            if (
                getattr(idx.transform(k), "parent", None) == n
                or getattr(idx.semantic(k), "support", None) == n
            ):
                raise Abstain("would_move_dependents")
        entities = [entity("focus", n, model)]
        anchor = None
        if s.reference:
            anchor, ref = self.bind(sc, idx, s.reference)
            if n == anchor or not self.table_support(sc, idx, idx.object(anchor)):
                raise Abstain("invalid_motion_reference")
            entities.append(entity("anchor", anchor, ref))
        op = dict(operation_id="op-1", target="focus")
        if s.displacement:
            measurement = s.metric.measured(text, "distance_m")
            op.update(
                operation="translate",
                direction=s.displacement,
                measurement=measurement,
                distance_m=measurement.metres,
                coordinate_frame="world",
            )
        else:
            goal = dict(
                relation=s.relation,
                reference="anchor" if anchor is not None else "table",
                region=s.region,
            )
            if s.metric.length:
                goal["offset"] = s.metric.offset(text)
            op.update(operation="move_relative", placement_goal=goal)
        plan = SceneEditPlan(entities=entities, operations=[op])
        turn = BrainTurn(
            protocol_version="task_understanding.v3.1",
            status="accepted",
            turn_kind="scene_edit",
            instruction=text,
            asset_catalog_revision=self.names.revision,
            scene_edit=plan,
        )
        check_effects(turn, text)
        trace.update(
            binding_ms=ms(start),
            binding=dict(asset=model.metadata_ref, target=n, reference=anchor),
            plan=plan.model_dump(mode="json", exclude_none=True),
        )
        auth = Fence(sc.raw_document(), "move", model.metadata_ref, n, None, anchor, s.relation)
        return sc, turn, GeometryCheck(self, auth, s)


class FastEdit(Engine):
    def __init__(self, app):
        super().__init__(app)
        self.heads.client.close()
        self.heads = EditHeads()
        self.binder = MoveBinder(app, self.names)

    def edit(self, text, operation, tokens, scene, trace, next_id=None):
        led = CURRENT.get()
        if led is None or led.source != text:
            led = Ledger(text, self.names, trace)
        with use_ledger(led):
            start = perf_counter()
            try:
                s = led.slots(operation, tokens)
                trace["slots"] = s.public()
            finally:
                trace["semantic_ms"] += ms(start)
            if s.initial_state:
                target = self.binder.new(s.target)
                if not (
                    s.operation == "add"
                    and s.initial_state == "empty"
                    and target.can_place
                    and target.category == "container"
                ):
                    raise Abstain("initial_state_not_supported")
            sc, turn, fence = self.binder.compile(s, text, scene, trace)
            doc = self.binder.preview(sc, turn, fence, trace, next_id=next_id if scene.objects else None)
            if s.initial_state:
                trace["verified_initial_state"] = s.initial_state
            return turn, fence, doc
