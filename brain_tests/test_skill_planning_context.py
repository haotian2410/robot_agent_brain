import json

from robot_agent_brain.contracts.task_intent import Operation, SpatialRelation
from robot_agent_brain.planning.context_builder import build_planner_context
from robot_agent_brain.skills.registry import REGISTRY
from test_recipe_state import task, move


def placement_task():
    value = task([Operation(operation_id="op-1", task_type="pick_and_place", source="a", destination="b",
                            placement_target={"kind": "relative_object", "reference": "b", "relation": "near"})])
    value.spatial_relations = [SpatialRelation(scope="goal", subject="a", relation="near", reference="b")]
    return value


def test_context_roles_goals_and_physical_projection():
    value = placement_task()
    context = build_planner_context(value, 101)
    op = context.operations[0]
    assert op.id == "op-1" and op.valid_roles == ("source", "destination")
    assert op.role_bindings.source == "a" and op.role_bindings.destination == "b"
    assert context.initial_state.held_entity == "a" and context.initial_state.gripper_occupied
    assert context.goals[0].reference == "b"
    assert "source=a" in context.semantic_summary
    payload = context.model_dump_json()
    for forbidden in ("asset_id", "position", "quaternion", "scale", "bbox", "joint",
                      "trajectory", "ik", "collision", "path", "mesh", "distance_m"):
        assert forbidden not in payload
    assert {e.id for e in context.entities} == {"a", "b"}


def test_context_binds_scene_ids_for_the_control_dialect():
    value = placement_task()
    context = build_planner_context(value, 101)
    assert [entity.scene_object_id for entity in context.entities] == [101, 102]
    assert context.operations[0].role_object_ids.source == 101
    assert context.operations[0].role_object_ids.destination == 102
    assert context.initial_state.held_scene_object_id == 101
    semantic_only = json.dumps(build_planner_context(value, 101, include_scene_ids=False).model_dump(
        mode="json", exclude_none=True))
    for forbidden in ("scene_object_id", "101", "102"):
        assert forbidden not in semantic_only


def test_context_external_holding_and_order():
    value = task([Operation(operation_id="op-1", task_type="grasp", target="a"),
                  move().model_copy(update={"depends_on": ["op-1"]})])
    context = build_planner_context(value, 999)
    assert context.initial_state.held_entity is None and context.initial_state.gripper_occupied
    assert [op.id for op in context.operations] == ["op-1", "op-2"]
    assert context.operations[1].depends_on == ["op-1"]
    assert context.operations[1].motion_direction == "right"
    assert "distance_m" not in context.model_dump_json()


def test_atomic_catalog_is_self_contained_not_recipes():
    definitions = [json.loads(line) for line in REGISTRY.prompt_catalog().splitlines()]
    assert {d["name"] for d in definitions} == {"locate", "move", "grasp", "release", "press", "pull", "push"}
    assert all(d["description"] and d["prompt_signature"] and d["effects"] for d in definitions)
    assert "pick_and_place" not in REGISTRY.prompt_catalog()


def test_only_bound_passive_joints_expose_current_state_and_limits():
    from robot_agent_brain.contracts.scene import parse_scene_document

    def mechanism(identifier, role, joints, current):
        return {"object_id_in_scene": identifier, "object_name_in_scene": f"object-{identifier}",
                "components": [{"component_type": "Transform", "properties": {}},
                               {"component_type": "RobotDriver", "properties": {
                    "role": role, "joint_sequence": joints, "joint_limits": {j: [0, 1] for j in joints},
                    "initial_joint_positions_rad": {j: 0.5 for j in joints},
                    "now_joint_positions_rad": current, "vendor_extension": "opaque"}}]}

    document = {"scene_schema_version": 1, "scene_id": 1, "scene_version": 0,
                "objects": [mechanism(101, "arm", ["arm_axis"], {"arm_axis": 0}),
                            mechanism(102, "passive", ["slide", "hinge", "unknown"],
                                      {"slide": 0.12, "hinge": 0.0}),
                            mechanism(103, "passive", ["unrelated"], {"unrelated": 0.3})]}
    scene = parse_scene_document(document).view
    ctx = build_planner_context(placement_task(), scene=scene)
    entities = [entity.model_dump(mode="json", exclude_none=True) for entity in ctx.entities]
    assert "mechanism_state" not in entities[0]
    assert entities[1]["mechanism_state"] == {
        "slide": {"current": 0.12, "limits": [0, 1]},
        "hinge": {"current": 0.0, "limits": [0, 1]},
        "unknown": {"limits": [0, 1]},
    }
    assert "unrelated" not in ctx.model_dump_json()

    document["objects"][1]["components"][1]["properties"].pop("now_joint_positions_rad")
    unmeasured = build_planner_context(placement_task(), scene=parse_scene_document(document).view)
    assert unmeasured.entities[1].mechanism_state is None
