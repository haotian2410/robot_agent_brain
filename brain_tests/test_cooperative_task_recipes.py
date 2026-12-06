import json
from pathlib import Path

import httpx
import pytest
from robot_agent_brain.contracts.control_skill_contract import ControlSkillContract
from robot_agent_brain.contracts.execution_v41 import ExecutionFeedbackV41
from robot_agent_brain.contracts.robot_setup import RobotRuntimeState
from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.models.task_understanding import TaskParseWireOutput
from robot_agent_brain.models.understanding_wire import encode

# The examples are the interface fixtures, including the command IDs in feedback.
from importlib.util import module_from_spec, spec_from_file_location
spec = spec_from_file_location("dual_recipe_examples",
    Path(__file__).resolve().parents[1] / "examples/dual_task_recipes/check_plans.py")
examples = module_from_spec(spec)
spec.loader.exec_module(examples)


def session_for(case, tmp_path, provider=None):
    path = tmp_path / "control_facts.json"
    path.write_text(json.dumps(case["control_facts"]))
    return examples.make_session(case, path, provider)


def plan(case, session):
    return session.run_task(case["commands"]["request_id"], case["instruction"])


@pytest.mark.parametrize("name", examples.NAMES)
def test_natural_language_protocol_selection_and_fixed_plan(name, tmp_path):
    case = examples.read(name)
    replies = iter([encode(case["understanding"]), {"recipes": [name]}])
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                             "message": {"content": json.dumps(next(replies))}}]})
    provider = QwenHTTPProvider("http://test/v1", "fixture", transport=httpx.MockTransport(respond))
    session = session_for(case, tmp_path, provider)
    result = plan(case, session)
    assert [x["stage"] for x in provider.calls] == ["task_understanding", "dual_operation_planning"]
    assert name in requests[-1]["response_format"]["json_schema"]["schema"]["properties"]["recipes"]["items"]["enum"]
    assert result.commands.model_dump(mode="json") == case["commands"]
    validation = result.planner_trace["skill_plan_validation"]
    assert {row["command_id"] for row in validation["command_operation_map"]} == {cmd.command_id for cmd in result.commands.commands}
    assert {row["operation_id"] for row in validation["command_operation_map"]} == set(case["recipe_paths"])
    assert validation["recipe_paths"] == case["recipe_paths"]
    assert validation["expected_holding"] == case["expected_holding"]
    assert session.arm_states.model_dump() == case["initial_runtime"]
    with pytest.raises(ValueError, match="adapter_unavailable"):
        session.mark_dispatched(result.commands)


@pytest.mark.parametrize("name", examples.NAMES)
def test_role_reversal_and_single_arm_gate(name, tmp_path):
    case = examples.read(name)
    swap = {"left": "right", "right": "left"}
    op = case["understanding"]["operations"][0]
    op["arm"] = swap[op["arm"]]
    case["initial_runtime"]["arms"] = {swap[s]: v for s, v in case["initial_runtime"]["arms"].items()}
    session = session_for(case, tmp_path)
    result = plan(case, session)
    for cmd, expected in zip(result.commands.commands, case["commands"]["commands"], strict=True):
        assert cmd.arm == swap[expected["arm"]]
        assert cmd.parameters == expected["parameters"]
    turn = TaskParseWireOutput.model_validate(case["understanding"]).to_brain_turn(case["instruction"])
    with pytest.raises(ValueError, match="robot_mode_locked"):
        session.pipeline.process_turn("single", turn, session.scene, locked_robot_mode="single")


@pytest.mark.parametrize("name", ["HoldTransmit", "PourWater"])
def test_failed_cooperation_blocks_descendants(name, tmp_path):
    case = examples.read(name)
    session = session_for(case, tmp_path)
    result = plan(case, session)
    envelope = session.prepare_sequence_execution_envelope(result.commands, session.pipeline.control_skill_contract,
                                                           session_id="example")
    feedback = ExecutionFeedbackV41.model_validate(case["failure_feedback"])
    feedback.validate_against(envelope)
    failed = next(i for i, cmd in enumerate(feedback.commands) if cmd.status == "failed")
    assert all(cmd.status == "not_run" for cmd in feedback.commands[failed + 1:])
    assert result.commands.commands[failed].command_id in result.commands.effective_dependencies()[result.commands.commands[failed + 1].command_id]
    for status in ("success", "failed", "unknown"):
        feedback.commands[failed + 1].status = status
        with pytest.raises(ValueError, match="dependency_failed"):
            feedback.validate_against(envelope)


@pytest.mark.parametrize("name,requirement", [("HoldTransmit", "confirmed_receiver_grasp"),
                                              ("PourWater", "stable_pour_receiver")])
def test_missing_guarantees_block_even_explicit_requests(name, requirement, tmp_path):
    case = examples.read(name)
    case["control_facts"]["guarantees"] = []
    with pytest.raises(ValueError, match=requirement):
        plan(case, session_for(case, tmp_path))


def ordinary(case, kind):
    op = case["understanding"]["operations"][0]
    op.clear()
    op.update(operation=kind, arm="left", target="bottle", depends_on=[])
    case["understanding"]["arm_usage"] = "unspecified"
    case["instruction"] = "左臂抓起瓶子"
    if kind == "release":
        op["reference"] = "destination_tray"
        case["instruction"] = "左臂把手里的瓶子放到终点"
    elif kind == "pick_and_place":
        op.pop("target")
        op.update(source="bottle", destination="destination_tray",
                  placement_target={"kind": "support_surface", "reference": "destination_tray", "relation": "on"})
        case["instruction"] = "左臂把瓶子放到终点托盘上"


@pytest.mark.parametrize("name,kind", [("PickTransmit", "grasp"), ("PutTransmit", "release")])
@pytest.mark.parametrize("evidence,expected", [("valid", True), ("direct", False), ("stale", False),
                                             ("missing", False), ("other_object", False)])
def test_automatic_transfer_requires_current_matching_control_evidence(name, kind, evidence, expected, tmp_path):
    case = examples.read(name)
    ordinary(case, kind)
    facts = case["control_facts"]
    row = facts["transfers"][0]
    if evidence == "direct":
        row["direct_reachable"] = True
    elif evidence == "stale":
        facts["scene_digest"] = "0" * 64
    elif evidence == "missing":
        facts["transfers"] = []
    elif evidence == "other_object":
        row["object_id"] = 8
    session = session_for(case, tmp_path)
    leaf = {"skill_name": "pick", "parameters": {"target": 10}} if kind == "grasp" else {
            "skill_name": "put", "parameters": {"target": 13}}
    session.pipeline.dual_skill_recipe = lambda req: {"operations": [
        {"operation_id": req.operations[0].operation_id, "steps": [leaf]}]}
    result = plan(case, session)
    assert (len({cmd.arm for cmd in result.commands.commands}) == 2) is expected
    assert result.commands.schema_version == "4.1"
    if expected:
        assert result.planner_trace["raw_skill_plan"][0]["recipes"] == [name]
    else:
        assert result.commands.commands[0].arm == "left"


def test_automatic_pick_and_place_preserves_destination_relation(tmp_path):
    case = examples.read("PutTransmit")
    ordinary(case, "pick_and_place")
    case["initial_runtime"]["arms"]["left"]["holding_object"] = None
    session = session_for(case, tmp_path)
    result = plan(case, session)
    assert result.planner_trace["raw_skill_plan"][0]["recipes"] == ["PickUp", "PutTransmit"]
    puts = [c.parameters for c in result.commands.commands if c.skill_name == "put"]
    assert puts == [{"target": 12}, {"target": 13}]


def test_mixed_goals_join_parent_dependencies_and_propagate_holding(tmp_path):
    case = examples.read("HoldTransmit")
    case["initial_runtime"]["arms"]["left"]["holding_object"] = None
    case["understanding"]["entities"].append({"entity_id":"destination_tray", "semantic_name":"destination_tray",
                                             "category":"surface"})
    case["understanding"]["operations"][0]["depends_on"] = ["op-1"]
    case["understanding"]["operations"].insert(0, {"operation":"grasp", "target":"bottle", "arm":"left"})
    case["understanding"]["operations"].append({"operation":"release", "target":"bottle",
        "reference":"destination_tray", "depends_on":["op-2"]})
    session = session_for(case, tmp_path)
    def ordinary_recipe(req):
        op = req.operations[0]
        if op.kind == "grasp":
            leaf = {"skill_name":"pick", "parameters":{"target":10}}
        else:
            assert req.runtime.arms["right"].holding_object == 10
            leaf = {"skill_name":"put", "parameters":{"target":13}}
        return {"operations":[{"operation_id":op.operation_id,"steps":[leaf]}]}
    session.pipeline.dual_skill_recipe = ordinary_recipe
    commands = plan(case, session).commands
    rows = commands.commands
    predecessors = commands.effective_dependencies()
    assert rows[0].command_id in predecessors[rows[1].command_id]
    assert rows[-2].command_id in predecessors[rows[-1].command_id]


@pytest.mark.parametrize("defect,error", [("cycle","cycle"), ("leaf","unregistered"), ("binding","binding_missing"),
                                         ("parameter","parameter_missing")])
def test_bad_registered_graph_fails_at_load(defect, error):
    contract = examples.read("control_contract")
    from robot_agent_brain.contracts.task_recipes import load_task_graphs, validate_recipes, TaskRecipe
    from pydantic import TypeAdapter
    graphs = load_task_graphs().model_dump()["graphs"]
    call = graphs["Pick"]["steps"][0]
    if defect == "cycle":
        call.update(skill="Pick", arguments={"object":"$object"})
    if defect == "leaf":
        call["skill"] = "typo"
    if defect == "binding":
        call["arguments"]["target"] = "$missing"
    if defect == "parameter":
        call["arguments"] = {}
    with pytest.raises(ValueError, match=error):
        validate_recipes(TypeAdapter(dict[str, TaskRecipe]).validate_python(graphs),
                         ControlSkillContract.model_validate(contract).skills)


@pytest.mark.parametrize("kind", ["assist_reachable", "both_reach_common_site"])
def test_confirmed_unreachable_without_transfer_never_exports(tmp_path, kind):
    case = examples.read("PickTransmit")
    ordinary(case, "grasp")
    case["control_facts"]["transfers"][0][kind] = False
    session = session_for(case, tmp_path)
    with pytest.raises(ValueError, match="transfer_unavailable"):
        plan(case, session)
    assert not session.exported_commands


@pytest.mark.parametrize("key", ["request_id", "robot_setup_revision", "profile_id", "skill_contract_revision"])
def test_mismatched_context_never_supplies_handoff_evidence(tmp_path, key):
    case = examples.read("HoldTransmit")
    case["control_facts"][key] = 99 if key == "robot_setup_revision" else "stale"
    with pytest.raises(ValueError, match="guarantee_missing"):
        plan(case, session_for(case, tmp_path))


def test_common_site_cannot_replace_terminal_destination(tmp_path):
    case = examples.read("PutTransmit")
    case["understanding"]["operations"][0]["destination"] = "transfer_tray"
    with pytest.raises(ValueError, match="common_site_is_final_destination"):
        plan(case, session_for(case, tmp_path))


def test_pour_uses_explicit_bound_return_sites(tmp_path):
    case = examples.read("PourWater")
    case["understanding"]["operations"][0].update(target="destination_tray", reference="transfer_tray")
    for site in ("transfer_tray", "destination_tray"):
        case["understanding"]["entities"].append({"entity_id": site, "semantic_name": site, "category": "surface"})
    result = plan(case, session_for(case, tmp_path))
    puts = [(c.arm, c.parameters["target"]) for c in result.commands.commands if c.skill_name == "put"]
    assert puts == [("left", 12), ("right", 13)]


def test_wrong_recipe_returned_by_model_is_rejected(tmp_path):
    case = examples.read("HoldTransmit")
    session = session_for(case, tmp_path)
    class WrongSelection:
        def select_dual_recipes(self, **kwargs):
            return {"recipes": ["PourWater"]}
    session.pipeline.skill_planner.provider = WrongSelection()
    session.pipeline.skill_planner.mode = "qwen"
    with pytest.raises(ValueError, match="selection_invalid"):
        plan(case, session)
    assert not session.exported_commands


def test_unregistered_task_does_not_fall_back_to_independent_arms(tmp_path):
    case = examples.read("PourWater")
    session = session_for(case, tmp_path)
    session.pipeline.task_graphs.graphs.pop("PourWater")
    with pytest.raises(ValueError, match="task_recipe_unregistered: PourWater"):
        plan(case, session)


def test_invalid_initial_holder_and_missing_arm_home(tmp_path):
    case = examples.read("HoldTransmit")
    case["initial_runtime"]["arms"]["left"]["holding_object"] = None
    with pytest.raises(ValueError, match="source_not_held"):
        plan(case, session_for(case, tmp_path))
    case = examples.read("PickTransmit")
    case["control_facts"]["home_arms"] = ["left"]
    with pytest.raises(ValueError, match="home_unavailable: right"):
        plan(case, session_for(case, tmp_path))


def test_cooperative_understanding_repair_keeps_rejected_response(tmp_path):
    case = examples.read("PourWater")
    good = encode(case["understanding"])
    from copy import deepcopy
    bad = deepcopy(good)
    bad["o"][0]["t"] = "invented_rest"
    replies = iter([bad, good, {"recipes": ["PourWater"]}])
    def respond(request):
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                              "message": {"content": json.dumps(next(replies))}}]})
    provider = QwenHTTPProvider("http://test/v1", "fixture", transport=httpx.MockTransport(respond))
    result = plan(case, session_for(case, tmp_path, provider))
    assert result.commands.model_dump(mode="json") == case["commands"]
    assert provider.last_raw_values["cooperative_understanding_rejected"] == bad
    assert provider.calls[1]["retry_reason"] == "cooperative_semantic_invalid"


@pytest.mark.parametrize("bottle_on_left", [True, False])
def test_unlocked_pour_uses_bottle_and_cup_image_roles(tmp_path, bottle_on_left):
    from robot_agent_brain.contracts.camera import CameraFrame

    case = examples.read("PourWater")
    case["instruction"] = "用双臂把瓶里的水倒进杯子"
    del case["understanding"]["operations"][0]["arm"]
    session = session_for(case, tmp_path)
    scene = session.scene
    ids = [2, 10, 11, 3] if bottle_on_left else [2, 11, 10, 3]
    frame = CameraFrame(camera_id="camera", scene_id=scene.scene_id, scene_version=scene.scene_version,
                        scene_sub_version=scene.scene_sub_version, width=100, height=100, rgb=b"fixture",
                        instance_boxes=[dict(scene_object_id=k, bbox=(0, i*200, 50, i*200+50))
                                        for i, k in enumerate(ids)])
    def capture(request):
        assert set(request.arm_instance_ids) == {2, 3}
        return frame
    session.capture = capture

    class Visual:
        def assign_arms(self, request):
            op, = request.operations
            assert (op.operation_kind, op.source, op.destination) == ("pour_water", 10, 11)
            choices = request.pour_image_distances()[op.operation_id]
            nearest = min(choices, key=lambda item: item["total_distance_px"])
            assert nearest["source_arm"] == ("left" if bottle_on_left else "right")
            assert nearest["source_arm"] != nearest["receiver_arm"]
            positions = {b.scene_object_id: b.bbox[1] for b in request.frame.instance_boxes}
            side = min(request.arm_labels, key=lambda a: abs(positions[request.arm_labels[a]]-positions[op.source]))
            return {"status":"assigned","assignments":[{"operation_id":op.operation_id,"arm":side}],
                    "arm_order":{side:[op.operation_id]}}

    session.pipeline.skill_planner.provider = Visual()
    result = plan(case, session)
    pours = [cmd.arm for cmd in result.commands.commands if cmd.skill_name == "pour"]
    assert pours == ["left" if bottle_on_left else "right"]
    assert result.commands.commands[0].arm != pours[0]
    frame.instance_boxes = [b for b in frame.instance_boxes if b.scene_object_id != 11]
    with pytest.raises(ValueError, match="arm_assignment_insufficient_evidence"):
        plan(case, session)


def test_shared_robot_body_resolves_profile_and_distinct_visual_grippers():
    from copy import deepcopy
    from robot_agent_brain.contracts.robot_profile import RobotProfileRegistry
    from robot_agent_brain.contracts.scene import parse_scene_document
    from robot_agent_brain.planning.arm_assignment_resolver import visual_arm_labels

    manifest = examples.read("profile")
    profile = manifest["profiles"]["fixture_only"]
    scene = profile["template"]
    scene["objects"] = [o for o in scene["objects"] if o["object_id_in_scene"] != 3]
    for side, oid in [("left", 14), ("right", 13)]:
        arm = profile["setup"]["arms"][side]
        arm.update(robot_object_id=2, end_effector=side + "_flange", gripper=side + "_gripper")
        tool = deepcopy(scene["objects"][0])
        tool["object_id_in_scene"] = oid
        tool["components"].append({"component_type": "RobotAttachment", "properties": {
            "parent_object_id": 2, "parent_link": arm["end_effector"], "child_link": "base"}})
        scene["objects"].append(tool)
    profile["robot_object_ids"] = profile["platform_object_ids"] = [2, 13, 14]
    registry = RobotProfileRegistry.model_validate(manifest)
    current = parse_scene_document(scene).view
    setup = registry.resolve_scene(current).setup
    assert visual_arm_labels(current, setup) == {"left": 14, "right": 13}
    scene["objects"][-1]["components"][-1]["properties"]["parent_link"] = "other"
    with pytest.raises(ValueError, match="arm_assignment_insufficient_evidence"):
        visual_arm_labels(parse_scene_document(scene).view, setup)


@pytest.mark.parametrize("kind,stroke", [("open", "pull"), ("close", "push")])
def test_drawer_graph_is_owned_by_brain(kind, stroke, tmp_path):
    from robot_agent_brain.contracts.grounded_task import GroundedTask
    from robot_agent_brain.planning.cooperative_tasks import plan_dual_turn
    from robot_agent_brain.contracts.task_recipes import load_task_graphs

    case = examples.read("PourWater")
    session = session_for(case, tmp_path)
    task = GroundedTask(instruction="操作把手", scene_id=1, scene_version=1,
        entities=[dict(entity_id="drawer", semantic_name="drawer", category="fixture", scene_object_id=10),
                  dict(entity_id="handle", semantic_name="handle", category="handle", scene_object_id=11)],
        operations=[dict(operation_id="op-drawer", task_type=kind, arm="left", target="drawer", reference="handle")])
    registry = ControlSkillContract.model_validate(dict(examples.read("control_contract"), operation_semantics={}))
    _, commands, _, _ = plan_dual_turn(task=task, scene=session.scene,
        profile=session.robot_profiles.profiles["fixture_only"], revision=1, runtime=session.arm_states,
        contract=registry, request_id="drawer", arm_usage="unspecified", planner=session.pipeline.skill_planner,
        recipe=None, capture=None, facts_path=None, graph_catalog=load_task_graphs())
    rows = commands.commands
    assert [r.skill_name for r in rows] == ["approach", "pick", stroke, "release", "retreat"]
    assert all(r.arm == "left" and r.depends_on == [] for r in rows)
    assert rows[2].parameters == {"distance": 0.12}
    assert rows[3].parameters == {"target": 11}


def test_reviewed_drawer_handoff_waits_for_same_arm_and_cross_arm_success(tmp_path):
    case = examples.read("PourWater")
    session = session_for(case, tmp_path)
    result = plan(case, session)
    envelope = session.prepare_sequence_execution_envelope(result.commands, session.pipeline.control_skill_contract,
                                                           session_id="drawer-test")
    # Interleave two arms. A failure on the left doesn't block independent right-hand work.
    base = envelope.commands.model_dump()
    skills = [("L1", "approach", {"target": 9}, []),
              ("L2", "pick", {"target": 9, "hold_force": 15}, []),
              ("R0", "lift_up", {"distance": .02}, []),
              ("L3", "pull", {"distance": .12, "direction": [0, 0, -1]}, []),
              ("L4", "release", {"target": 9}, []),
              ("L5", "retreat", {"target": 9}, []),
              ("R1", "approach", {"target": 9}, ["L5"])]
    from robot_agent_brain.contracts.commands_sequence_v41 import CommandsFileV41
    commands = CommandsFileV41.model_validate(dict(base, commands=[
        dict(command_id=k, arm="left" if k.startswith("L") else "right", skill_name=s,
             parameters=p, depends_on=deps) for k, s, p, deps in skills]))
    ControlSkillContract.model_validate(examples.read("control_contract")).validate_commands(commands)
    envelope = envelope.model_copy(update={"commands": commands})
    statuses = ["success", "success", "success", "failed", "not_run", "not_run", "not_run"]
    feedback = ExecutionFeedbackV41.model_validate(dict(case["failure_feedback"], session_id="drawer-test",
        commands=[dict(command_id=c.command_id, arm=c.arm, status=status)
                  for c, status in zip(commands.commands, statuses, strict=True)]))
    feedback.validate_against(envelope)
    for i in (4, 5, 6):
        feedback.commands[i].status = "success"
        with pytest.raises(ValueError, match="dependency_failed"):
            feedback.validate_against(envelope)
        feedback.commands[i].status = "not_run"


@pytest.mark.parametrize("instruction,phrase", [
    ("左臂将瓶子放到公共点，再由右臂放在终点托盘左侧5厘米", "5厘米"),
    ("Transfer the bottle via the shared site, then put it 5 cm to the left of the final tray", "5 cm"),
])
def test_handoff_metric_landing_only_on_final_recipient(tmp_path, instruction, phrase):
    case = examples.read("PutTransmit")
    case["instruction"] = instruction
    case["understanding"]["operations"][0]["placement_target"] = {
        "kind": "relative_object", "reference": "destination_tray", "relation": "left_of",
        "offset": {"measurement": {"operation_id": "op-1", "field": "placement_offset",
                                    "clause": instruction, "phrase": phrase, "value": 5, "unit": "cm"}}}
    result = plan(case, session_for(case, tmp_path))
    puts = [c for c in result.commands.commands if c.skill_name == "put"]
    assert [(c.arm, c.parameters) for c in puts] == [
        ("left", {"target": 12}), ("right", {"target": 13, "relation": "behind", "distance_m": .05})]
    assert len(result.commands.commands) == len(case["commands"]["commands"])
