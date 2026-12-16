"""Explicit semantic projection: never serialize GroundedTask to the planner.

The control atomic-skill dialect addresses objects by their integer scene ID,
so the planning round receives those IDs next to the semantic roles.  Geometry,
poses and metadata references stay Python-only.
"""
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat
from ..contracts.scene import RobotDriverProperties
from ..contracts.task_intent import PlacementTarget


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MechanismJoint(StrictModel):
    current: FiniteFloat | None = None
    limits: tuple[FiniteFloat, FiniteFloat] | None = None


class PlannerEntity(StrictModel):
    id: str
    scene_object_id: int | None = None
    name: str
    category: str
    mechanism_state: dict[str, MechanismJoint] | None = None


class PlannerRoleBindings(StrictModel):
    source: str | None = None
    destination: str | None = None
    target: str | None = None
    reference: str | None = None


class PlannerRoleObjectIds(StrictModel):
    """The same roles resolved to the identifiers the control command accepts."""
    source: int | None = None
    destination: int | None = None
    target: int | None = None
    reference: int | None = None


def operation_valid_roles(operation):
    return tuple(role for role in PlannerRoleBindings.model_fields if getattr(operation, role) is not None)


class PlannerOperation(StrictModel):
    id: str
    type: str
    semantic_intent: str
    role_bindings: PlannerRoleBindings
    role_object_ids: PlannerRoleObjectIds | None = None
    valid_roles: tuple[str, ...]
    depends_on: list[str] = Field(default_factory=list)
    placement_target: PlacementTarget | None = None
    motion_direction: str | None = None


class PlannerGoal(StrictModel):
    relation: str
    subject: str
    reference: str | None = None


class PlannerInitialState(StrictModel):
    held_entity: str | None = None
    held_scene_object_id: int | None = None
    gripper_occupied: bool = False


class PlannerContext(StrictModel):
    instruction: str
    semantic_summary: str
    operations: list[PlannerOperation]
    entities: list[PlannerEntity]
    goals: list[PlannerGoal]
    initial_state: PlannerInitialState


def _mechanism_states(scene, object_ids):
    states = {}
    for obj in scene.objects:
        if obj.object_id_in_scene not in object_ids:
            continue
        for component in obj.components:
            if component.component_type != "RobotDriver" or component.properties.get("role") != "passive":
                continue
            # Scene v1 permits additional vendor fields. Validate only the
            # portion of the driver that is published to semantic planning.
            fields = ("role", "joint_sequence", "joint_limits", "now_joint_positions_rad")
            driver = RobotDriverProperties.model_validate({
                key: component.properties[key] for key in fields if key in component.properties
            })
            measured = driver.now_joint_positions_rad or {}
            if not measured:
                # A deployment range alone is not a measured mechanism state.
                continue
            limits = driver.joint_limits or {}
            states[obj.object_id_in_scene] = {
                name: MechanismJoint(current=measured.get(name), limits=limits.get(name))
                for name in driver.joint_sequence
            }
    return states


def build_planner_context(task, held_object=None, *, include_scene_ids=True, scene=None):
    """Project the grounded task for the planning round.

    ``include_scene_ids`` is on for the control atomic dialect, which addresses
    objects by integer scene ID.  The dual-arm dialect binds IDs in Python, so
    it stays on the semantic-only projection.
    """
    operations = []
    relevant = set()
    object_ids = {entity.entity_id: entity.scene_object_id for entity in task.entities}
    for op in task.operations:
        roles = operation_valid_roles(op)
        bindings = {role: getattr(op, role) for role in roles}
        relevant.update(bindings.values())
        semantic = op.task_type.value + " " + " ".join(f"{k}={v}" for k, v in bindings.items())
        if op.task_type in {"open", "close"} and op.distance_m is not None:
            semantic += f" stroke_distance_m={op.distance_m:g}"
        operations.append(PlannerOperation(id=op.operation_id, type=op.task_type.value,
            semantic_intent=semantic, role_bindings=PlannerRoleBindings(**bindings),
            role_object_ids=PlannerRoleObjectIds(**{role: object_ids.get(entity_id) for role, entity_id in bindings.items()}) if include_scene_ids else PlannerRoleObjectIds(),
            valid_roles=roles,
            depends_on=list(op.depends_on), placement_target=op.placement_target,
            motion_direction=op.motion_direction.value if op.motion_direction else None))
    goals = [PlannerGoal(relation=r.relation.value, subject=r.subject, reference=r.reference)
             for r in task.spatial_relations if r.scope == "goal"]
    for goal in goals:
        relevant.add(goal.subject)
        if goal.reference:
            relevant.add(goal.reference)
    held_entity = next((e.entity_id for e in task.entities if e.scene_object_id == held_object), None)
    if held_entity:
        relevant.add(held_entity)
    states = _mechanism_states(scene, {object_ids.get(key) for key in relevant}) if scene is not None else {}
    summary = [f"{op.id}: {op.semantic_intent}" for op in operations]
    summary.extend(f"goal: {g.subject} {g.relation} {g.reference or ''}".strip() for g in goals)
    return PlannerContext(instruction=task.instruction, semantic_summary="\n".join(summary), operations=operations,
        entities=[PlannerEntity(id=e.entity_id, scene_object_id=e.scene_object_id if include_scene_ids else None,
                                name=e.semantic_name, category=e.category,
                                mechanism_state=states.get(e.scene_object_id))
                  for e in task.entities if e.entity_id in relevant],
        goals=goals, initial_state=PlannerInitialState(held_entity=held_entity,
            held_scene_object_id=held_object if include_scene_ids else None,
            gripper_occupied=held_object is not None))
