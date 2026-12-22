"""Typed amends to *unexecuted* goals. Never reuse a command or a lease."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..contracts.spatial import EXTREME_SPATIAL_RELATIONS, HALF_SPATIAL_RELATIONS, ResolvedSelectionRelation
from ..contracts.turn import BrainTurn
from ..grounding.scene_relation_resolver import SceneRelationResolver
from ..semantics.recovery_frame import StepFields, text


class PendingProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene_digest: str
    turn: BrainTurn

    def check_snapshot(self, scene_digest, revision):
        if (not revision or not scene_digest or self.scene_digest != scene_digest
                or self.turn.asset_catalog_revision != revision):
            raise ValueError("failure_context_candidate_snapshot_changed")


class PendingSelection(PendingProposal):
    """Replace just the predicate contributed by a previous answer.

    Keeping the typed answer on the existing role preserves the noun, other
    filters, quantities, placement and the identity of every other participant.
    The new predicate must still ground uniquely in the current scene.
    """
    role: str
    criterion: Literal["color", "rank", "region"]

    @staticmethod
    def _slot(turn, role, criterion):
        frame = StepFields(turn)
        keys = frame.subjects_for(role)
        matches = [e for e in frame.entities if text(e.entity_id) in keys]
        if len(matches) != 1:
            return None, None
        subject, = matches
        if criterion == "region":
            allowed = HALF_SPATIAL_RELATIONS
            anchors = {"table", *(e.entity_id for e in frame.entities if e.semantic_name == "table")}
        else:
            allowed, anchors = EXTREME_SPATIAL_RELATIONS, {None}
        filters = [r for r in frame.relations if r.scope == "selection" and r.subject == subject.entity_id
                   and r.relation in allowed and r.reference in anchors]
        return subject, filters[0] if len(filters) == 1 else None

    @classmethod
    def capture(cls, turn, change, scene_digest):
        if (not turn or not turn.task_intent or not turn.asset_catalog_revision
                or not scene_digest or len(turn.task_intent.operations) != 1
                or change.get("field") not in {"selection", "color"}):
            return None
        role = change["subject_role"]
        value = change["value"]
        criterion = ("color" if isinstance(value, str) else "region"
                     if isinstance(value, dict) and value.get("reference") == "table" else "rank")
        entity, predicate = cls._slot(turn, role, criterion)
        if (not entity or entity.scene_object_ids or entity.dialogue_ref or entity.dialogue_ref_set
                or entity.all_available or entity.count != 1):
            return None
        if criterion == "color":
            if not entity.color or entity.color != value:
                return None
        elif not (predicate and isinstance(value, dict) and predicate.relation == value.get("relation")):
            return None
        return cls(scene_digest=scene_digest, turn=turn.model_copy(deep=True), role=role, criterion=criterion)

    def revise(self, change, *, scene_digest, revision):
        self.check_snapshot(scene_digest, revision)
        turn = self.turn.model_copy(deep=True)
        subject, predicate = self._slot(turn, self.role, self.criterion)
        value = getattr(change, self.criterion, None)
        if self.criterion == "color" and subject and subject.color and value:
            subject.color = value
        elif self.criterion != "color" and predicate and value:
            predicate.relation = value
        else:
            raise ValueError("failure_context_candidate_snapshot_changed")
        return BrainTurn.model_validate(turn.model_dump(mode="json"))


class PendingTransfer(PendingProposal):
    """A priority edit can only permute the previously bound member set."""
    members: list[int] = Field(min_length=2)
    destination: int

    @classmethod
    def from_result(cls, turn, result, scene_digest):
        intent, task = turn.task_intent, result.grounded_task
        if not (scene_digest and intent and task and turn.asset_catalog_revision
                and len(intent.operations) == 1 and len(task.operations) > 1):
            return None
        operation = intent.operations[0]
        if (operation.task_type != "pick_and_place" or turn.initial_robot_asset
                or any(e.dialogue_ref or e.dialogue_ref_set for e in intent.entities)
                or any(op.task_type != "pick_and_place" for op in task.operations)):
            return None
        # Changing the order must not change pairings or which hand holds what.
        ids = {e.entity_id: e.scene_object_id for e in task.entities}
        sources = [ids[op.source] for op in task.operations]
        destinations = {ids[op.destination] for op in task.operations}
        if (len(destinations) != 1 or destinations.intersection(sources)
                or len(set(sources)) != len(sources)
                or len({op.arm for op in task.operations}) > 1):
            return None
        return cls(turn=turn, scene_digest=scene_digest, members=sources,
                   destination=next(iter(destinations)))

    def bindings(self, first, scene, *, scene_digest, revision):
        self.check_snapshot(scene_digest, revision)
        if first not in EXTREME_SPATIAL_RELATIONS:
            raise ValueError("failure_context_candidate_snapshot_changed")
        by_id = {obj.object_id_in_scene: obj for obj in scene.objects}
        op, = self.turn.task_intent.operations
        candidates = [by_id[key] for key in self.members]
        chosen = SceneRelationResolver().resolve(candidates,
            [ResolvedSelectionRelation(relation=first)], scene, op.source)
        if len(chosen) != 1:
            return None
        head = chosen[0].object_id_in_scene
        return {op.source: [head, *(i for i in self.members if i != head)],
                op.destination: [self.destination]}


class PendingSequence(PendingProposal):
    """One bound choice, or independent already grounded transfers.

    An order amendment owns a permutation, not entities, poses, or commands.
    Plans with shared moving endpoints are not independent permutations.
    """
    bindings: dict[str, int]

    @classmethod
    def from_result(cls, turn, result, scene_digest):
        intent, task = turn.task_intent, result.grounded_task
        if (not scene_digest or not intent or not task or not turn.asset_catalog_revision
                or turn.initial_robot_asset or not intent.operations
                or len(intent.operations) != len(task.operations)):
            return None
        bound = {e.entity_id: e.scene_object_id for e in task.entities}
        if set(bound) != {e.entity_id for e in intent.entities} or None in bound.values():
            return None
        if len(intent.operations) == 1:
            op, actual = intent.operations[0], task.operations[0]
            # A single, unambiguous pointer. A prior grasp-and-transfer
            # or a pending group cannot be revived as "the same one".
            if (op.task_type not in {"grasp", "open", "close"}
                    or op.arm not in {None, "single"} or intent.arm_usage not in {"unspecified", "single_required"}
                    or set(bound) != {op.target} or len(task.entities) != 1
                    or (op.operation_id, op.task_type, op.target)
                    != (actual.operation_id, actual.task_type, actual.target)):
                return None
            return cls(turn=turn.model_copy(deep=True), scene_digest=scene_digest, bindings=bound)
        if intent.arm_usage != "unspecified":
            return None
        sources, destinations = set(), set()
        previous = None
        for op, actual in zip(intent.operations, task.operations):
            if (op.task_type != "pick_and_place" or op.arm not in {None, "single"}
                    or (op.operation_id, op.source, op.destination, op.task_type)
                    != (actual.operation_id, actual.source, actual.destination, actual.task_type)
                    or op.source not in bound or op.destination not in bound
                    or (op.depends_on and op.depends_on != [previous])
                    or (op.placement_target and op.placement_target.reference != op.destination)):
                return None
            previous = op.operation_id
            sources.add(bound[op.source])
            destinations.add(bound[op.destination])
        if sources & destinations or len(sources) != len(intent.operations):
            return None
        return cls(turn=turn.model_copy(deep=True), scene_digest=scene_digest, bindings=bound)

    def permute(self, order, instruction, *, scene_digest, revision):
        self.check_snapshot(scene_digest, revision)
        intent = self.turn.task_intent
        if sorted(order) != list(range(1, len(intent.operations) + 1)):
            raise ValueError("order_must_be_a_complete_permutation")
        turn = self.turn.model_copy(deep=True)
        turn.instruction = turn.task_intent.instruction = instruction
        # IDs and serial dependencies belong to the time slots. Move the
        # entire typed operation, including destination, offset and frame.
        turn.task_intent.operations = [
            intent.operations[i - 1].model_copy(deep=True, update={
                "operation_id": slot.operation_id, "depends_on": list(slot.depends_on)})
            for i, slot in zip(order, intent.operations)]
        return (BrainTurn.model_validate(turn.model_dump(mode="json")),
                {role: [key] for role, key in self.bindings.items()})
