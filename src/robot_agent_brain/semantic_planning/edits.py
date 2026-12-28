"""Bind and preflight a single, independently authorized edit."""

from __future__ import annotations

import math
from dataclasses import replace
from time import perf_counter

from robot_agent_brain.context_v3.edit_authority import check_effects
from robot_agent_brain.contracts.turn import BrainTurn, SceneEditPlan
from robot_agent_brain.scene.component_access import SceneIndex

from .binding import Binder, Fence, MultipleMatches
from .edit_arguments import NEW_OBJECT
from .edit_fields import Abstain, Ledger
from .geometry import CURRENT, GeometryCheck, box, mid, use_ledger
from .util import ms


def entity(role, n, asset):
    return {
        "entity_id": role,
        "category": "object",
        "semantic_name": asset.name,
        "scene_object_ids": [n],
    }


def revise(turn, trace, op):
    data = turn.scene_edit.model_dump(mode="json", exclude_none=True)
    data["operations"] = [op]
    plan = SceneEditPlan.model_validate(data)
    trace["plan"] = plan.model_dump(mode="json", exclude_none=True)
    return turn.model_copy(update={"scene_edit": plan})


class AwaitSelection:
    """An unbound edit can only create a question, never a world write."""

    verified = False

    def __call__(self, before, after):
        raise ValueError("unconfirmed_target")


class MoveBinder(Binder):
    def selection_turn(self, slots, ledger, matches):
        # One independent, fully parsed patient. A history role (e.g. last
        # created) cannot break a tie in the current named set. Keep the
        # normal chooser in charge of the candidates and of the next reply.
        # Do not strip filters or references to express a simpler selector.
        if (
            slots.operation not in {"update_properties", "remove"}
            or slots.reference is not None
            or slots.target.color
            or slots.target.table
            or slots.target.selection
            or NEW_OBJECT.search(ledger.gaps)
            or len(matches) < 2
            or len({item.metadata_ref for item in matches.values()}) != 1
        ):
            return None
        action = {
            "operation_id": "op-1",
            "operation": slots.operation,
            "target": "focus",
        }
        if slots.paint:
            action["properties"] = {"color": slots.paint}
        focus = {
            "entity_id": "focus",
            "category": "object",
            "semantic_name": next(iter(matches.values())).name,
        }
        turn = BrainTurn(
            protocol_version="task_understanding.v3.1",
            status="accepted",
            turn_kind="scene_edit",
            instruction=ledger.source,
            asset_catalog_revision=self.names.revision,
            scene_edit=SceneEditPlan(entities=[focus], operations=[action]),
        )
        check_effects(turn, ledger.source)
        return turn

    def bind(self, sc, index, role, reference=None, relation=None):
        if relation not in {"nearest", "farthest"}:
            return super().bind(sc, index, role, reference, relation)
        if reference is None or role.selection:
            raise Abstain("incomplete_comparison")
        origin = mid(box(self, sc, index, reference))[:2]
        ranks = [
            (math.dist(origin, mid(box(self, sc, index, n))[:2]), n, asset)
            for n, asset in self.candidates(sc, index, role, reference).items()
        ]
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
            op = turn.scene_edit.operations[0].model_dump(
                mode="json", exclude_none=True
            )
            if s.metric.length:
                op["placement_goal"]["offset"] = s.metric.offset(text).model_dump(
                    mode="json"
                )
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
        if getattr(
            idx.transform(n), "parent", None
        ) is not None or not self.table_support(sc, idx, idx.object(n)):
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
        op = {"operation_id": "op-1", "target": "focus"}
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
            goal = {
                "relation": s.relation,
                "reference": "anchor" if anchor is not None else "table",
                "region": s.region,
            }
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
            binding={"asset": model.metadata_ref, "target": n, "reference": anchor},
            plan=plan.model_dump(mode="json", exclude_none=True),
        )
        auth = Fence(
            sc.raw_document(), "move", model.metadata_ref, n, None, anchor, s.relation
        )
        return sc, turn, GeometryCheck(self, auth, s)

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
                target = self.new(s.target)
                if not (
                    s.operation == "add"
                    and s.initial_state == "empty"
                    and target.can_place
                    and target.category == "container"
                ):
                    raise Abstain("initial_state_not_supported")
            try:
                sc, turn, fence = self.compile(s, text, scene, trace)
            except MultipleMatches as conflict:
                turn = self.selection_turn(s, led, conflict.matches)
                if turn is None:
                    raise
                trace.update(
                    choice_required=sorted(conflict.matches),
                    reason="grounding_ambiguous",
                )
                return turn, AwaitSelection(), None
            doc = self.preview(
                sc, turn, fence, trace, next_id=next_id if scene.objects else None
            )
            if s.initial_state:
                trace["verified_initial_state"] = s.initial_state
            return turn, fence, doc
