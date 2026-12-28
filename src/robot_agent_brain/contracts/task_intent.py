from __future__ import annotations

from enum import StrEnum
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema
from .spatial import (PLACEMENT_TARGET_KINDS, SpatialRelation, TabletopRegion)
from .scene import SceneId
from .measured_length import MeasuredLength, PlacementOffset


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskType(StrEnum):
    LOCATE = "locate"
    SEARCH = "search"
    MOVE = "move"
    GRASP = "grasp"
    RELEASE = "release"
    PICK_AND_PLACE = "pick_and_place"
    PRESS = "press"
    OPEN = "open"
    CLOSE = "close"
    PICK_TRANSMIT = "pick_transmit"
    PUT_TRANSMIT = "put_transmit"
    HOLD_TRANSMIT = "hold_transmit"
    POUR_WATER = "pour_water"

    @property
    def dual_recipe(self):
        return {
            TaskType.PICK_TRANSMIT: "PickTransmit", TaskType.PUT_TRANSMIT: "PutTransmit",
            TaskType.HOLD_TRANSMIT: "HoldTransmit", TaskType.POUR_WATER: "PourWater",
        }.get(self)


class Direction(StrEnum):
    LEFT = "left"
    RIGHT = "right"
    FRONT = "front"
    BACK = "back"
    UP = "up"
    DOWN = "down"


class MotionScale(StrEnum):
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"


class QuantityMode(StrEnum):
    SINGLE = "single"
    CANDIDATE_POOL = "candidate_pool"
    ALL = "all"


class PlacementTarget(StrictModel):
    offset: PlacementOffset | None = None
    kind: str = Field(pattern=r"^(" + "|".join(PLACEMENT_TARGET_KINDS) + r")$")
    reference: str | None = None
    relation: str | None = None
    # A robot placement records the requested tabletop region; unlike the
    # editor it does not compute or guarantee a collision-free landing point.
    region: TabletopRegion | None = None

    @model_validator(mode="after")
    def validate_semantics(self):
        if self.offset and (not self.reference or self.region or self.relation not in {
                "left", "right", "front", "back", "left_of", "right_of", "front_of", "behind", "up", "down", "above", "below"}):
            raise ValueError("placement_offset_direction_required")
        if self.kind == "relative_object" and (not self.reference or not self.relation):
            raise ValueError("relative_object placement requires reference and relation")
        if self.kind == "container_interior" and self.relation not in {None, "inside"}:
            raise ValueError("container placement relation must be inside")
        if self.kind == "free_space" and self.relation is not None:
            raise ValueError("free_space placement allows an optional support reference, not a relation")
        return self


class TaskEntity(StrictModel):
    view_index: SkipJsonSchema[int | None] = Field(default=None, exclude_if=lambda v: v is None, ge=0)
    entity_id: str = Field(pattern=r"^[\w-]+$")
    semantic_name: str = Field(default="")
    category: str = Field(min_length=1)
    color: str | None = None
    tags: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    count: int = Field(default=1, ge=1)
    quantity_mode: QuantityMode = QuantityMode.SINGLE
    dialogue_ref: bool = False
    dialogue_ref_set: bool = False
    all_available: bool = False
    select_count_from_candidates: bool = False
    scene_object_ids: list[SceneId] = Field(default_factory=list)
    category_only: bool = False
    exclude_scene_object_ids: list[SceneId] = Field(default_factory=list)


class VisualTarget(StrictModel):
    group_id: str = Field(min_length=1,max_length=80)
    description: str = Field(min_length=1)
    layer: int | None = Field(default=None,ge=1)


class Operation(StrictModel):
    visual_target: SkipJsonSchema[VisualTarget | None] = Field(default=None, exclude_if=lambda v: v is None)
    mechanism_layer: SkipJsonSchema[int | None] = Field(default=None, exclude_if=lambda v: v is None, ge=1)
    operation_id: str = Field(pattern=r"^op-[\w-]+$")
    task_type: TaskType
    source: str | None = None
    destination: str | None = None
    target: str | None = None
    reference: str | None = None
    motion_direction: Direction | None = None
    measurement: MeasuredLength | None = None
    distance_m: float | None = Field(default=None, gt=0, le=2)
    motion_scale: MotionScale | None = None
    placement_target: PlacementTarget | None = None
    depends_on: list[str] = Field(default_factory=list)
    arm: Literal["left", "right", "single"] | None = None
    assignment_mode: str = Field(default="broadcast", pattern=r"^(broadcast|pairwise|repeat_all|relation_matched)$")

    @model_validator(mode="before")
    @classmethod
    def metric_move(cls, value):
        if isinstance(value, dict) and value.get("task_type") in {"move", "open", "close"} and value.get("measurement"):
            quantity = MeasuredLength.model_validate(value["measurement"])
            if quantity.field != "distance_m":
                raise ValueError("measurement_binding_mismatch")
            if value.get("distance_m") is None:
                return {**value, "distance_m": quantity.metres, "motion_scale": None}
        return value

    @property
    def destination_entity(self):
        # A standalone release places the currently held source at its reference.
        return self.destination or (self.reference if self.task_type == TaskType.RELEASE else None)

    @model_validator(mode="after")
    def validate_operation(self):
        from ..semantics.operation_contracts import validate_operation_contract
        validate_operation_contract(self)
        return self


class TaskIntent(StrictModel):
    @property
    def requires_dual(self):
        return (self.arm_usage == "both_required" or any(op.task_type.dual_recipe for op in self.operations)
                or {op.arm for op in self.operations} >= {"left", "right"})

    def require_single_arm_compatible(self):
        if self.requires_dual:
            from ..errors import BrainError
            raise BrainError("robot_mode_locked", "robot_setup", "当前会话为单臂模式，此任务需要双臂。")

    instruction: str = Field(min_length=1)
    arm_usage: Literal["unspecified", "both_required"] = "unspecified"
    entities: list[TaskEntity]
    operations: list[Operation]
    spatial_relations: list[SpatialRelation] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_references(self):
        if (len(self.operations) == 2 and "完成后再" in self.instruction
                and self.operations[0].operation_id not in self.operations[1].depends_on):
            raise ValueError("task_explicit_dependency_missing")
        entity_ids = {item.entity_id for item in self.entities}
        # A reference may be a declared task entity or a registered
        # environment reference (for example ``table``/``桌面``).  The latter
        # is resolved against the concrete scene by the grounding layer; it is
        # never silently converted into a synthetic TaskEntity.
        from ..semantics.scene_references import SceneReferenceCatalog
        catalog = SceneReferenceCatalog()
        def known_reference(value):
            return value in entity_ids or catalog.lookup(value) is not None
        if len(entity_ids) != len(self.entities):
            raise ValueError("task_semantic_invalid: entity_id must be unique")
        operation_ids = {item.operation_id for item in self.operations}
        if len(operation_ids) != len(self.operations):
            raise ValueError("task_semantic_invalid: operation ids must be unique")
        previous = set()
        for operation in self.operations:
            refs = {value for value in (operation.source, operation.destination, operation.target, operation.reference) if value}
            unknown = {value for value in refs if not known_reference(value)}
            if unknown:
                raise ValueError(f"task_semantic_invalid: operation references unknown entities: {sorted(unknown)}")
            if operation.task_type in {TaskType.OPEN, TaskType.CLOSE} and not operation.reference:
                from ..semantics.operation_contracts import mechanism_owner
                entity = next((item for item in self.entities if item.entity_id == operation.target), None)
                if entity is None or not mechanism_owner(entity.semantic_name):
                    raise ValueError(f"task_semantic_invalid: {operation.task_type.value} requires target and reference")
            if not set(operation.depends_on) <= previous:
                raise ValueError("task_semantic_invalid: invalid operation depends_on")
            previous.add(operation.operation_id)
            if (operation.placement_target and operation.placement_target.reference
                    and not known_reference(operation.placement_target.reference)):
                raise ValueError("task_semantic_invalid: unknown placement reference")
        for relation in self.spatial_relations:
            if relation.subject not in entity_ids or (relation.reference and not known_reference(relation.reference)):
                raise ValueError("task_semantic_invalid: spatial relation references unknown entities")
        return self
