import pytest

from robot_agent_brain.contracts.grounded_task import GroundedTask
from robot_agent_brain.contracts.scene import parse_scene_document
from robot_agent_brain.contracts.task_intent import Operation
from robot_agent_brain.planning.scene_arm_tasks import plan_dual_scene
from test_component_runtime import object_


@pytest.fixture
def scene():
    objects = []
    for oid, name, x in [(2, "LeftArm", -.3), (3, "RightArm", .3), (8, "banana", .2),
                          (9, "cube", 0), (11, "apple", -.2)]:
        obj = object_(oid, name, position=(x, 0, 0)).model_dump(mode="json")
        obj["object_name_in_scene"] = name
        if oid in {2, 3}:
            obj["components"].extend([
                {"component_type": "MetadataRef", "properties": {"type": "robot", "path": "$LIBRARY_SERVER/1"}},
                {"component_type": "RobotDriver", "properties": {"role": "arm", "joint_sequence": ["joint1"], "joint_limits": {"joint1": [-1, 1]}}}])
        objects.append(obj)
    arms = [{"arm_name": arm, "object_id_in_scene": oid, "arm_in_robot": "arm1"}
            for arm, oid in [("arm1", 2), ("arm2", 3)]]
    return parse_scene_document({"scene_schema_version": 1, "scene_config": {"arm_count": 2, "arms": arms},
                                 "objects": objects}).view


def plan(scene, operations, *, held=None, usage="unspecified"):
    task = GroundedTask(instruction="搬运", scene_id=scene.scene_id, scene_version=scene.scene_version,
                        entities=[{"entity_id": name, "semantic_name": name, "category": "graspable",
                                   "scene_object_id": oid} for oid, name in [(8, "banana"), (9, "cube"), (11, "apple")]],
                        operations=operations)
    commands, _ = plan_dual_scene("test", task, scene, held, arm_usage=usage)
    return [row.model_dump(mode="json", by_alias=True) for row in commands.commands]


def transfer(arm=None):
    return Operation(operation_id="op-1", task_type="pick_and_place", source="banana", destination="cube",
                     placement_target={"kind": "support_surface", "reference": "cube", "relation": "on"},
                     arm=arm)


@pytest.mark.parametrize("explicit,held,expected_arm,skill", [
    (None, {}, "arm2", "PickAndPlace"), ("single", {}, "arm2", "PickAndPlace"),
    ("left", {}, "arm1", "PickAndPlace"), ("right", {}, "arm2", "PickAndPlace"),
    (None, {"arm2": 11}, "arm1", "PickAndPlace"), (None, {"arm1": 8}, "arm1", "PlaceOn")])
def test_dual_scene_assigns_only_the_needed_arm(scene, explicit, held, expected_arm, skill):
    cmd, = plan(scene, [transfer(explicit)], held=held)
    assert (cmd["arm"], cmd["skill_name"], cmd["depends_on"]) == (expected_arm, skill, [])
    if skill == "PlaceOn":
        assert cmd["parameters"]["target"] == 9
    else:
        assert (cmd["parameters"]["PickUp"]["target"], cmd["parameters"]["PlaceOn"]["target"]) == (8, 9)


def test_no_substitution_for_occupied_explicit_arm_or_requested_cooperation(scene):
    with pytest.raises(ValueError, match="dual_arm_assignment_required"):
        plan(scene, [transfer("right")], held={"arm2": 11})
    with pytest.raises(ValueError, match="dual_recipe_capability_unsupported"):
        plan(scene, [transfer()], usage="both_required")


def test_standalone_release_uses_holding_arm(scene):
    op = Operation(operation_id="op-1", task_type="release", target="banana", reference="cube",
                   placement_target={"kind": "support_surface", "reference": "cube", "relation": "on"})
    with pytest.raises(ValueError, match="dual_arm_assignment_required"):
        plan(scene, [op])
    cmd, = plan(scene, [op], held={"arm1": 8})
    assert (cmd["arm"], cmd["skill_name"], cmd["parameters"]["target"]) == ("arm1", "PlaceOn", 9)


def test_single_grasp_and_two_independent_grasps(scene):
    first = Operation(operation_id="op-1", task_type="grasp", target="banana")
    second = Operation(operation_id="op-2", task_type="grasp", target="apple")
    cmd, = plan(scene, [first])
    assert (cmd["arm"], cmd["skill_name"], cmd["parameters"]["target"]) == ("arm2", "PickUp", 8)
    commands = plan(scene, [first, second], usage="both_required")
    assert [(c["arm"], c["parameters"]["target"]) for c in commands] == [("arm2", 8), ("arm1", 11)]


def test_pour_still_gets_two_distinct_arm_roles(scene):
    op = Operation(operation_id="op-1", task_type="pour_water", source="banana", destination="apple")
    commands = plan(scene, [op], usage="both_required")
    pour, = [row for row in commands if row["skill_name"] == "Pour"]
    assert (pour["pouring_arm"], pour["receiving_arm"]) == ("arm2", "arm1")


@pytest.mark.parametrize("held", [{"arm1": 8}, {"arm2": 11}, {"arm1": 8, "arm2": 11}])
def test_pour_reuses_only_confirmed_grips_without_old_command_ids(scene, held):
    op = Operation(operation_id="op-1", task_type="pour_water", source="banana", destination="apple")
    commands = plan(scene, [op], held=held)
    picks = [c for c in commands if c["skill_name"] == "PickUp"]
    assert {c["parameters"]["target"] for c in picks} == {8, 11} - set(held.values())
    pours = [c for c in commands if c["skill_name"] == "Pour"]
    assert len(pours) == 1
    assert (pours[0]["pouring_arm"], pours[0]["receiving_arm"]) == ("arm1", "arm2")
    assert pours[0]["depends_on"] == [c["command_id"] for c in picks]
    releases = [c for c in commands if c["skill_name"] == "PlaceOn"]
    assert len(releases) == len(picks)
    for c in releases:
        assert c["arm"] not in held
        assert c["parameters"]["return_to_pickup"] == picks[0]["command_id"]
    assert all(c["skill_name"] != "move_to" for c in commands)


def test_dual_hardware_contract_does_not_mistake_one_root_for_one_arm(scene):
    from robot_agent_brain.planning.scene_arm_tasks import unsupported_arm_topology
    from types import SimpleNamespace
    assert unsupported_arm_topology(scene) is None
    assert unsupported_arm_topology(None) is None
    config = {"arms":[{"arm_name":f"arm{i}", "object_id_in_scene":2,
                      "arm_in_robot":f"arm{i}"} for i in (1, 2)], "arm_count":2}
    shared = SimpleNamespace(raw_document=lambda: {"scene_config":config})
    assert unsupported_arm_topology(shared)[0] == "dual_requires_distinct_roots"
    config["arm_count"] = 4
    assert unsupported_arm_topology(shared)[0] == "unsupported_arm_count"
