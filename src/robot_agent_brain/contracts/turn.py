from __future__ import annotations
from enum import StrEnum
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .task_intent import TaskIntent, TaskEntity, Direction, MotionScale
from .spatial import EXTREME_SPATIAL_RELATIONS, TABLETOP_REGIONS, PlacementHint, SpatialRelation, TabletopRegion
from .robot_setup import RobotSetupRequest, RobotAssetSwitchRequest
from ..semantics.scene_references import CanonicalReference
from .scene_edit_rules import (
    MOTION_ALLOWED, MOTION_FIELDS, SCALE_FIELDS, SCALE_MODES,
    LAYOUT_OPERATIONS, PROPERTY_OPERATIONS, FRAME_OPERATIONS, DISTANCE_FIELDS, REQUIRED, RELATION_PAIR,
)
from .arrangement import ArrangementSpec
from .measured_length import MeasuredLength, PlacementOffset

class ExcludedMember(BaseModel):
    """A ranked member of this role's pool, never a predicted scene ID."""
    model_config = ConfigDict(extra="forbid")
    rl: Literal[*sorted(k.value for k in EXTREME_SPATIAL_RELATIONS)]
    pool: int | None = Field(default=None, ge=2, strict=True)


class ExcludedColor(BaseModel):
    """A negative filter within a participant's pool, not its resulting paint."""
    model_config = ConfigDict(extra="forbid")
    cl: str = Field(min_length=1)


ExcludedTerm = str | ExcludedMember | ExcludedColor


class TurnStatus(StrEnum):
    ACCEPTED = "accepted"
    CLARIFICATION_REQUIRED = "clarification_required"
    UNSUPPORTED_TASK = "unsupported_task"

class TurnKind(StrEnum):
    ROBOT_CONFIG = "robot_config"
    ROBOT_TASK = "robot_task"
    SCENE_EDIT = "scene_edit"
    SCENE_LAYOUT = "scene_layout"
    SCENE_QUERY = "scene_query"
    SESSION_CONTROL = "session_control"
    UNSUPPORTED_TASK = "unsupported_task"


class SceneLayoutRelation(StrEnum):
    LEFT_OF = "left_of"
    RIGHT_OF = "right_of"
    FRONT_OF = "front_of"
    BEHIND = "behind"
    ABOVE = "above"
    BELOW = "below"
    NEAR = "near"
    ON = "on"
    INSIDE = "inside"


class SelectionRelation(BaseModel):
    """A relation used to filter existing scene candidates."""
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1)
    predicate: str = Field(min_length=1)
    reference: str | None = None


class PlacementGoal(BaseModel):
    """A relation describing where an edit should place its target."""
    model_config = ConfigDict(extra="forbid")
    relation: Literal[
        "on", "inside", "near", "left_of", "right_of", "front_of", "behind",
    ]
    reference: str = Field(min_length=1)
    region: Literal[*TABLETOP_REGIONS, "center"] | None = None
    offset: PlacementOffset | None = None


_SCENE_LAYOUT_RELATION_ALIASES = {
    "back_of": SceneLayoutRelation.BEHIND,
    "back": SceneLayoutRelation.BEHIND,
    "后面": SceneLayoutRelation.BEHIND,
    "后方": SceneLayoutRelation.BEHIND,
}

class SceneEditIntent(BaseModel):
    """One operation in a SceneEditPlan; never a standalone turn payload."""
    model_config = ConfigDict(extra="forbid")
    operation: Literal["add", "remove", "replace", "translate", "rotate", "orient", "move_relative", "update_properties", "update", "scale"]
    posture: Literal["flat", "upright"] | None = None
    operation_id: str | None = Field(default=None, pattern=r"^op-[\w-]+$")
    depends_on: list[str] = Field(default_factory=list)
    replacement_entity: str | None = None
    scale_mode: Literal["multiply", "set"] | None = None
    scale_xyz: tuple[float, float, float] | None = None
    scale_direction: Literal["enlarge", "shrink"] | None = None
    scale_amount: Literal["small", "medium", "large"] | None = None
    # Placement controls are deliberately separate from generic properties.
    placement_hint: PlacementHint | None = None
    placement_region: TabletopRegion | None = None
    target: str = Field(min_length=1)
    placement_goal: PlacementGoal | None = None
    placement_offset: PlacementOffset | None = None
    relation: SceneLayoutRelation | None = None
    reference: str | None = None
    properties: dict[str, str | float | bool] = Field(default_factory=dict)
    direction: Direction | None = None
    measurement: MeasuredLength | None = None
    distance_m: float | None = Field(default=None, gt=0, le=2)
    motion_scale: MotionScale | None = None
    coordinate_frame: Literal["world", "object_local"] = "world"
    axis: Literal["x", "y", "z"] | None = None
    angle_deg: float | None = None
    pivot: Literal["origin"] = "origin"
    explicit_robot: bool = False

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_position_hint(cls, values):
        """Accept the one historical Qwen field without opening arbitrary props.

        Older prompts occasionally emitted ``properties.position_hint`` for a
        centered placement.  It is a semantic placement control, not a Scene
        component property, so normalize only the exact supported value.
        """
        if not isinstance(values, dict):
            return values
        props = values.get("properties")
        if isinstance(props, dict) and "position_hint" in props:
            value = props.get("position_hint")
            if value != "center":
                raise ValueError("scene_edit_properties_unsupported: position_hint must be center")
            if values.get("placement_hint") not in (None, "center"):
                raise ValueError("scene_edit_placement_hint_conflict")
            values = dict(values)
            values["placement_hint"] = values.get("placement_hint") or "center"
            new_props = dict(props)
            new_props.pop("position_hint", None)
            values["properties"] = new_props
        return values

    @model_validator(mode="before")
    @classmethod
    def normalize_non_placement_default_hint(cls, values):
        """Drop the model's harmless ``any`` default outside placement ops.

        The v3 prompt uses ``placement_hint=any`` as the default for placement
        operations.  Some Qwen responses repeat that default on translate,
        rotate, scale, remove, or property updates even though it has no
        meaning for those operations.  Treat only this exact no-op value as a
        transport normalisation; explicit ``center`` or a placement region is
        still rejected by the semantic validator instead of being guessed.
        """
        if not isinstance(values, dict):
            return values
        operation = values.get("operation", values.get("type"))
        if operation in {"translate", "rotate", "remove", "replace", "update_properties", "scale"}:
            hint = values.get("placement_hint")
            region = values.get("placement_region")
            if hint == "any" and region is None:
                values = dict(values)
                values["placement_hint"] = None
                return values
        return values

    @model_validator(mode="before")
    @classmethod
    def normalize_rotation_direction(cls, values):
        """Normalize a redundant clockwise/counter-clockwise model cue.

        The v3 wire schema represents a rotation with ``axis`` and
        ``angle_deg``. Qwen sometimes also emits ``direction=left/right``
        for requests such as “向右转四分之一圈”. That cue is safe to
        consume only for a Z-axis rotation with an explicit angle; other
        direction values are not guessed.
        """
        if not isinstance(values, dict) or values.get("operation", values.get("type")) != "rotate":
            return values
        direction = values.get("direction")
        axis = values.get("axis")
        angle = values.get("angle_deg")
        if direction is None:
            return values
        if direction in {"left", "right"} and axis == "z" and isinstance(angle, (int, float)):
            values = dict(values)
            magnitude = abs(float(angle))
            # Top-view convention: left/CCW is +Z; right/CW is -Z.
            values["angle_deg"] = magnitude if direction == "left" else -magnitude
            values["direction"] = None
            return values
        return values

    @model_validator(mode="before")
    @classmethod
    def normalize_placement_goal(cls, values):
        """Flatten the canonical placement goal into the legacy edit fields.

        The public v3 shape keeps selection relations and placement goals
        separate, while the existing editor continues to consume the stable
        ``relation/reference`` fields.  Both representations are accepted,
        but conflicting values are rejected deterministically.
        """
        if not isinstance(values, dict) or values.get("placement_goal") is None:
            return values
        goal = values["placement_goal"]
        if isinstance(goal, PlacementGoal):
            goal = goal.model_dump(mode="json")
        if not isinstance(goal, dict):
            return values
        values = dict(values)
        relation = values.get("relation")
        reference = values.get("reference")
        if relation is not None and relation != goal.get("relation"):
            raise ValueError("scene_edit_placement_goal_conflict")
        if reference is not None and reference != goal.get("reference"):
            raise ValueError("scene_edit_placement_goal_conflict")
        if goal.get("offset") is not None:
            if (values.get("placement_offset") is not None and
                    PlacementOffset.model_validate(values["placement_offset"]) != PlacementOffset.model_validate(goal["offset"])):
                raise ValueError("scene_edit_placement_goal_conflict")
            values["placement_offset"] = goal["offset"]
        values["relation"] = goal.get("relation")
        values["reference"] = goal.get("reference")
        if goal.get("region") == "center":
            if (goal.get("relation") != "on" or values.get("placement_region") is not None
                    or values.get("placement_hint") not in (None, "center")):
                raise ValueError("scene_edit_placement_goal_conflict")
            values["placement_hint"] = "center"
        elif goal.get("region") is not None:
            if values.get("placement_region") not in (None, goal["region"]):
                raise ValueError("scene_edit_placement_goal_conflict")
            values["placement_region"] = goal["region"]
        return values

    @field_validator("relation", mode="before")
    @classmethod
    def normalize_relation(cls, value):
        if value is None or isinstance(value, SceneLayoutRelation):
            return value
        if not isinstance(value, str):
            return value
        normalized = value.strip().casefold()
        return _SCENE_LAYOUT_RELATION_ALIASES.get(normalized, normalized)

    @model_validator(mode="after")
    def paired_relation(self):
        import math
        if self.placement_hint == "touching" and (self.operation != "add" or self.placement_offset
                or self.relation not in {"near", "left_of", "right_of", "front_of", "behind"}):
            raise ValueError("scene_edit_touching_requires_planar_add")
        if self.placement_offset and (self.operation not in {"add", "move_relative", "update"}
                or self.relation not in {"left_of","right_of","front_of","behind","above","below"}
                or self.placement_region or not self.reference):
            raise ValueError("placement_offset_direction_required")
        required = REQUIRED.get(self.operation, ())
        if ("posture" in required) != (self.posture is not None):
            raise ValueError("scene_edit_posture_required_or_forbidden")
        if ("replacement_entity" in required) != (self.replacement_entity is not None):
            raise ValueError("scene_replace_entity_required_or_forbidden")
        if self.replacement_entity == self.target:
            raise ValueError("scene_replace_requires_distinct_entities")
        scale_fields = tuple(getattr(self, key) for key in SCALE_FIELDS)
        if self.operation == "scale":
            numeric, fuzzy = (all((getattr(self, key) is not None) == (key in mode)
                                 for key in SCALE_FIELDS) for mode in SCALE_MODES)
            if not (numeric or fuzzy):
                raise ValueError("scene_scale_modes_exclusive")
            if self.scale_xyz is not None and not all(math.isfinite(v) and v > 0 for v in self.scale_xyz):
                raise ValueError("scene_scale_invalid")
        elif any(v is not None for v in scale_fields):
            raise ValueError("scene_edit_fields_forbidden: scale")
        if len({getattr(self, key) is None for key in RELATION_PAIR}) != 1:
            raise ValueError("task_semantic_invalid: scene edit relation/reference must be paired")
        if self.operation in {"translate", "move_relative"} and not (self.direction or self.relation):
            raise ValueError("task_semantic_invalid: translation requires direction or relation")
        if self.operation == "rotate" and any(getattr(self, key) is None for key in required):
            raise ValueError("task_semantic_invalid: rotation requires axis and angle")
        fields = {key: getattr(self, key) for key in MOTION_FIELDS}
        allowed = MOTION_ALLOWED[self.operation]
        if any(value is not None and key not in allowed for key, value in fields.items()):
            raise ValueError(f"scene_edit_fields_forbidden: {self.operation}")
        if self.placement_hint is not None or self.placement_region is not None:
            if self.operation not in LAYOUT_OPERATIONS:
                raise ValueError(f"scene_edit_fields_forbidden: {self.operation}")
            if self.placement_region is not None and self.relation != SceneLayoutRelation.ON:
                raise ValueError("scene_edit_placement_region_requires_on")
        if self.relation == SceneLayoutRelation.ON and self.operation in LAYOUT_OPERATIONS:
            # A missing hint means ordinary placement and is intentionally
            # handled as ``any`` by the deterministic Python grid policy.
            pass
        if self.operation == "move_relative" and self.reference is None:
            raise ValueError("scene_edit_relative_reference_missing")
        if self.operation == "translate" and all(getattr(self, key) is not None for key in DISTANCE_FIELDS):
            raise ValueError("scene_edit_distance_modes_exclusive")
        if self.properties and self.operation not in PROPERTY_OPERATIONS:
            raise ValueError("scene_edit_properties_forbidden")
        if self.operation not in FRAME_OPERATIONS and self.coordinate_frame != "world":
            raise ValueError("scene_edit_coordinate_frame_forbidden")
        if any(dep == self.operation_id for dep in self.depends_on if self.operation_id is not None):
            raise ValueError("scene_edit_dependency_self_reference")
        return self


class AssetChoice(BaseModel):
    """Exact OLS model identity selected for an add/replace entity."""
    model_config = ConfigDict(extra="forbid")
    entity_id: str = Field(min_length=1)
    asset_key: str = Field(pattern=r"^model:[0-9]+$")


class SceneEditPlan(BaseModel):
    """Ordered edits sharing the same entity/selection contract as robot tasks."""
    model_config = ConfigDict(extra="forbid")
    scene_basis: Literal["current", "original"] = "current"
    entities: list[TaskEntity] = Field(min_length=1)
    relations: list[SpatialRelation] = Field(default_factory=list)
    operations: list[SceneEditIntent] = Field(min_length=1)
    scene_refs: list[CanonicalReference] = Field(default_factory=list)
    asset_choices: list[AssetChoice] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_selectors(self):
        from ..semantics.scene_references import SceneReferenceCatalog
        catalog = SceneReferenceCatalog()
        ids = {entity.entity_id for entity in self.entities}
        declared_scene_refs = {ref.raw_value for ref in self.scene_refs}
        # Validate selectors declared in this payload immediately.  External
        # references (registered table aliases or an as-yet-unbound scene
        # object such as ``window``) are resolved against the concrete scene
        # later; rejecting them here would lose the useful
        # ``scene_reference_unresolved`` diagnostic.
        internal_relations = [relation for relation in self.relations
                              if relation.reference is None or relation.reference in ids]
        for relation in self.relations:
            if relation.subject not in ids:
                raise ValueError("scene_edit_unknown_selector: " + relation.subject)
        TaskIntent(instruction="scene selection", entities=self.entities,
                   operations=[], spatial_relations=internal_relations)
        for identifier in ids:
            selectors = [r for r in self.relations if r.subject == identifier and r.scope == "selection"]
            for reference in {r.reference for r in selectors}:
                kinds = {r.relation.value for r in selectors if r.reference == reference}
                if any({a,b} <= kinds for a,b in [("leftmost","rightmost"),("frontmost","backmost"),
                                                 ("highest","lowest"),("nearest","farthest")]):
                    raise ValueError("scene_edit_selection_conflict: opposing extrema require distinct entity roles")
        for op in self.operations:
            if op.target not in ids:
                raise ValueError("scene_edit_unknown_selector")
            if op.replacement_entity is not None and op.replacement_entity not in ids:
                raise ValueError("scene_replace_unknown_entity")
            # ``op.reference`` may be an environment/scene reference.  The
            # resolver, not the wire model, determines whether it exists in
            # the active scene.  A wire parser declares such references in
            # ``scene_refs``; direct callers remain strict by default.
            if (op.reference and op.reference not in ids
                    and catalog.lookup(op.reference) is None
                    and op.reference not in declared_scene_refs):
                raise ValueError("scene_edit_unknown_reference_selector")
        operation_ids = [op.operation_id for op in self.operations if op.operation_id is not None]
        if len(operation_ids) != len(set(operation_ids)):
            raise ValueError("scene_edit_duplicate_operation_id")
        seen_operations = set()
        for op in self.operations:
            if not set(op.depends_on) <= seen_operations:
                raise ValueError("scene_edit_invalid_dependency")
            if op.operation_id:
                seen_operations.add(op.operation_id)
        return self

    def validate_semantics(self, *, allow_unresolved_references=False):
        """Validate cross-field selectors after wire normalization.

        The live Qwen adapter calls this after formal model validation.  Known
        environment aliases and unresolved scene-object names are retained so
        the scene resolver can produce a precise unresolved/ambiguous error.
        """
        from ..semantics.scene_references import SceneReferenceCatalog
        catalog = SceneReferenceCatalog()
        if self.scene_basis not in {"current", "original"}:
            raise ValueError("scene_basis_unavailable: " + str(self.scene_basis))
        ids = {entity.entity_id for entity in self.entities}
        declared_scene_refs = {ref.raw_value for ref in self.scene_refs}
        if len(ids) != len(self.entities):
            raise ValueError("scene_edit_duplicate_entity_id")
        choice_ids = [choice.entity_id for choice in self.asset_choices]
        if len(choice_ids) != len(set(choice_ids)):
            raise ValueError("scene_edit_duplicate_asset_choice")
        if any(choice.entity_id not in ids for choice in self.asset_choices):
            raise ValueError("scene_edit_asset_choice_unknown_entity")
        for relation in self.relations:
            if relation.subject not in ids:
                raise ValueError("scene_edit_unknown_selector: " + relation.subject)
            is_catalog_reference = relation.reference and catalog.lookup(relation.reference) is not None
            if (relation.reference and relation.reference not in ids and not is_catalog_reference
                    and relation.reference not in declared_scene_refs and not allow_unresolved_references):
                raise ValueError("scene_edit_unknown_reference_selector: " + relation.reference)
        for op in self.operations:
            if op.target not in ids:
                raise ValueError("scene_edit_unknown_selector: " + op.target)
            if op.replacement_entity is not None and op.replacement_entity not in ids:
                raise ValueError("scene_replace_unknown_entity: " + op.replacement_entity)
            is_catalog_reference = op.reference and catalog.lookup(op.reference) is not None
            if (op.reference and op.reference not in ids and not is_catalog_reference
                    and op.reference not in declared_scene_refs and not allow_unresolved_references):
                raise ValueError("scene_edit_unknown_reference_selector: " + op.reference)
        operation_ids = [op.operation_id for op in self.operations if op.operation_id is not None]
        if len(operation_ids) != len(set(operation_ids)):
            raise ValueError("scene_edit_duplicate_operation_id")
        seen_operations = set()
        for op in self.operations:
            if not set(op.depends_on) <= seen_operations:
                raise ValueError("scene_edit_invalid_dependency")
            if op.operation_id:
                seen_operations.add(op.operation_id)
        return self

class SceneQueryIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query_type: Literal["count", "existence", "position", "state", "neighbors", "relation", "selection"]
    entities: list[TaskEntity] = Field(min_length=1)
    relations: list[SpatialRelation] = Field(default_factory=list)
    target: str
    reference: str | None = None
    predicate: Literal["left_of", "right_of", "front_of", "behind", "above", "below", "on"] | None = None
    evidence_source: Literal["scene", "image"] = "scene"

    @model_validator(mode="after")
    def query_selectors(self):
        entity_ids = {e.entity_id for e in self.entities}
        from ..semantics.scene_references import SceneReferenceCatalog
        catalog = SceneReferenceCatalog()
        internal_relations = [relation for relation in self.relations
                              if relation.reference is None or relation.reference in entity_ids]
        for relation in self.relations:
            if relation.reference is not None and relation.reference not in entity_ids \
                    and catalog.lookup(relation.reference) is None:
                raise ValueError("query_reference_missing")
        # Validate entity-to-entity selectors with the shared TaskIntent rules;
        # environment references are resolved later against the scene.
        TaskIntent(instruction="query", entities=self.entities, operations=[], spatial_relations=internal_relations)
        if self.target not in entity_ids:
            raise ValueError("query_target_missing")
        if any(r.scope != "selection" for r in self.relations):
            raise ValueError("query_requires_selection_relations")
        if self.query_type == "selection" and not any(r.subject == self.target for r in self.relations):
            raise ValueError("query_selection_requires_explicit_selector")
        if self.query_type == "relation":
            if self.reference is None or self.predicate is None:
                raise ValueError("query_relation_requires_reference_and_predicate")
            SpatialRelation(scope="selection", subject=self.target, reference=self.reference, relation=self.predicate)
            if self.reference not in entity_ids and catalog.lookup(self.reference) is None:
                raise ValueError("query_reference_missing")
        # A count/existence query may scope its candidates to an environment
        # reference such as ``table``/``桌面``.  Relation predicates remain
        # exclusive to query_type=relation; selection queries express their
        # reference inside ``relations``.  The previous blanket rejection of
        # top-level reference made otherwise valid prompts like
        # “桌面上一共有多少个钢笔” fail semantic validation.
        elif self.query_type == "position" and self.reference is not None and self.predicate is None:
            if self.reference not in entity_ids and catalog.lookup(self.reference) is None:
                raise ValueError("query_reference_missing")
            if self.reference == self.target:
                raise ValueError("query_subject_reference_same")
        elif self.predicate is not None or (
                self.reference is not None and self.query_type not in {"count", "existence"}):
            raise ValueError("query_predicate_requires_relation_query")
        return self

class SessionControlIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pause", "resume", "close"]

class BrainTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol_version: Literal["task_understanding.v2", "task_understanding.v3", "task_understanding.v3.1"] = "task_understanding.v3"
    status: TurnStatus
    turn_kind: TurnKind
    instruction: str
    clarification_question: str | None = None
    task_intent: TaskIntent | None = None
    scene_edit: SceneEditPlan | None = None
    arrangement_spec: ArrangementSpec | None = None
    scene_query: SceneQueryIntent | None = None
    session_control: SessionControlIntent | None = None
    robot_setup_request: RobotSetupRequest | None = None
    robot_asset_switch: RobotAssetSwitchRequest | None = None
    initial_robot_asset: str | None = None
    # Omitted kinds, appearances or ranked members, scoped to the exact participant.
    role_exclusions: dict[str, list[ExcludedTerm]] = Field(default_factory=dict, exclude_if=lambda items: not items)
    # A language-only U cannot tell whether the quoted noun is a registered
    # simulator class. Preserve the absence of a quantity through projection.
    implicit_quantities: list[str] = Field(default_factory=list, exclude_if=lambda items: not items)
    # A spoken set size is a claim about a selection domain. It never
    # authorizes picking that many objects. The desired size lives on the noun.
    selection_pools: dict[str, int] = Field(default_factory=dict, exclude_if=lambda items: not items)
    # Only the internal operation-to-origin join, never an extra command field.
    operation_steps: dict[str,str] = Field(default_factory=dict, exclude_if=lambda items: not items)
    # Only local role names. Scene IDs are never exposed to U-Robot.
    focus_complements: list[str] = Field(default_factory=list, exclude_if=lambda items: not items)
    # The planner names an object and can additionally require it to be in
    # hand. Runtime identity is resolved only after the language request.
    held_roles: list[str] = Field(default_factory=list, exclude_if=lambda items: not items)
    # Catalog identity is captured with the understanding result.  Geometry
    # resolution must not silently reinterpret a turn against a later OLS
    # revision.
    asset_catalog_revision: str | None = None

    def require_legacy_execution(self):
        """Temporary fail-closed boundary until session v3 routing is installed."""
        if self.status != TurnStatus.ACCEPTED:
            return
        if self.robot_setup_request is not None or self.turn_kind == TurnKind.ROBOT_CONFIG:
            raise ValueError("robot_setup_profile_not_registered")
        if self.task_intent and (self.task_intent.requires_dual or
                                any(op.arm in {"left", "right"}
                                    for op in self.task_intent.operations)):
            raise ValueError("dual_arm_execution_not_configured")

    @model_validator(mode="after")
    def one_payload(self):
        if self.status == TurnStatus.ACCEPTED and self.clarification_question is not None:
            raise ValueError("accepted turn cannot contain clarification_question")
        payloads = {
            TurnKind.ROBOT_CONFIG: self.robot_setup_request,
            TurnKind.ROBOT_TASK: self.task_intent,
            TurnKind.SCENE_EDIT: self.scene_edit,
            TurnKind.SCENE_LAYOUT: self.arrangement_spec,
            TurnKind.SCENE_QUERY: self.scene_query,
            TurnKind.SESSION_CONTROL: self.session_control,
        }
        if self.status != TurnStatus.ACCEPTED:
            if any(value is not None for value in payloads.values()) or self.robot_asset_switch is not None:
                raise ValueError("rejected turn must not contain actionable payloads")
            return self
        if self.turn_kind == TurnKind.UNSUPPORTED_TASK:
            raise ValueError("unsupported turn must have unsupported_task status")
        if self.robot_setup_request is not None and self.turn_kind not in {TurnKind.ROBOT_CONFIG, TurnKind.ROBOT_TASK}:
            raise ValueError("robot_setup_request_requires_robot_turn")
        if self.robot_asset_switch is not None and self.turn_kind != TurnKind.ROBOT_CONFIG:
            raise ValueError("robot_asset_switch_requires_robot_config")
        if self.turn_kind in payloads and payloads[self.turn_kind] is None and self.robot_asset_switch is None:
            raise ValueError("turn payload is missing")
        expected = 2 if self.turn_kind == TurnKind.ROBOT_TASK and self.robot_setup_request is not None else 1
        if self.turn_kind == TurnKind.ROBOT_CONFIG and self.robot_asset_switch is not None:
            expected = 0
        if sum(value is not None for value in payloads.values()) != expected:
            raise ValueError("turn must contain exactly one payload")
        return self
