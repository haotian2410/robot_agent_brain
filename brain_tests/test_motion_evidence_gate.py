import json
import httpx
import pytest
from robot_agent_brain.semantics.motion_evidence import resolve_motion_evidence, normalize_scene_motion
from robot_agent_brain.contracts.turn import SceneEditIntent, SceneEditPlan


@pytest.mark.parametrize("text,metres", [
    ("move the apple right 1 millimeter", .001),
    ("move the apple right 1 millimetre", .001),
    ("把苹果向右移动1毫米", .001),
    ("Use the left arm to move the left apple five centimeters to the right", .05),
])
def test_provider_keeps_bound_action_and_verified_length(text, metres):
    from robot_agent_brain.models.task_understanding import TaskParseOutput
    response = {"status": "accepted", "turn_kind": "robot_task",
                "entities": [{"id": "a", "name": "apple", "category": "fruit"}],
                "operations": [{"type": "move", "target": "a", "arm": "left",
                                "motion_direction": "right", "distance_m": metres}]}
    operation, = TaskParseOutput.model_validate(response).to_task_intent(text).operations
    assert (operation.arm, operation.motion_direction, operation.distance_m) == ("left", "right", metres)


@pytest.mark.parametrize("text", ["苹果向右移动", "move apple right"])
def test_model_distance_cannot_fill_missing_user_distance(text):
    edit = SceneEditPlan(entities=[dict(entity_id="target", semantic_name='apple', category='fruit', count=1, quantity_mode='single')], operations=[SceneEditIntent(operation='translate', direction='right', distance_m=0.01, target="target")])
    with pytest.raises(ValueError, match="motion_distance_evidence_missing"):
        normalize_scene_motion(text, edit)


@pytest.mark.parametrize("phrase,scale", [("一点","small"),("一些","medium"),("很多","large"),
                                         ("a little","small"),("some","medium"),("a lot","large")])
def test_scale_requires_matching_language(phrase, scale):
    text = "苹果向右移动" + phrase if not phrase.isascii() else "move apple right " + phrase
    span = resolve_motion_evidence(text, 1)[0]
    assert span.motion_scale == scale and span.distance_m is None


@pytest.mark.parametrize("text,expected", [
    ("让苹果往东挪5厘米", "right"),
    ("将苹果往西挪0.05米", "left"),
    ("让苹果往北挪5厘米", "front"),
    ("将苹果往南移动5厘米", "back"),
])
def test_compass_motion_words_bind_to_tabletop_axes(text, expected):
    span = resolve_motion_evidence(text, 1)[0]
    assert span.direction == expected and span.distance_m == pytest.approx(.05)


def test_qwen_missing_distance_is_blocked_not_delivery_or_network_failure(tmp_path):
    from robot_agent_brain.application import BrainApplication
    from robot_agent_brain.config import BrainConfig
    from robot_agent_brain.models.qwen_http import QwenHTTPProvider
    output = {"status":"accepted", "turn_kind":"robot_task",
              "entities":[{"id":"a", "name":"apple", "category":"fruit"}],
              "operations":[{"type":"move", "target":"a", "motion_direction":"right", "distance_m":.01}]}
    provider = QwenHTTPProvider("http://example/v1", "qwen-test", transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"choices":[{"message":{"content":json.dumps(output)}, "finish_reason":"stop"}]})), understanding_wire_format="full")
    app = BrainApplication(BrainConfig(output_dir=str(tmp_path), model="qwen-test"), provider=provider)
    report = app.handle("用机械臂把苹果向右移动")
    assert report.run_status == "blocked" and report.error.code == "motion_distance_evidence_missing"
    assert not report.scene_created and "commands" not in report.artifacts
    assert len(report.metrics["model_calls"]) == 1


@pytest.mark.parametrize("basis,expected", [("center_to_center", -.05), ("reference_boundary", -.15), ("edge_to_edge", -.17)])
def test_edit_landing_is_based_on_actual_bounds_and_anchor(basis, expected):
    from types import SimpleNamespace
    from robot_agent_brain.scene.placement_offset import edit_landing
    from robot_agent_brain.scene.scene_graph import WorldTransform
    from robot_agent_brain.contracts.measured_length import PlacementOffset
    offset = PlacementOffset(basis=basis, measurement=dict(operation_id="op-1", field="placement_offset",
        clause="Put A 5 cm to the left of B", phrase="5 cm", value=5, unit="cm"))
    identity = ((1,0,0),(0,1,0),(0,0,1))
    ref = SimpleNamespace(local_aabb_min_m=(-.1,-.2,0),local_aabb_max_m=(.1,.2,.1))
    item = SimpleNamespace(local_aabb_min_m=(0,-.01,0),local_aabb_max_m=(.04,.01,.04))
    pose = edit_landing("left_of", offset, ref, WorldTransform((0,0,0),identity),
                        item, WorldTransform((.3,.3,.1),identity))
    assert pose.position == pytest.approx((expected-.02,0,.1))


@pytest.mark.parametrize("wrong", ["unit","operation_id","clause"])
def test_measure_cannot_migrate_between_actions(wrong):
    from robot_agent_brain.contracts.measured_length import MeasuredLength
    from types import SimpleNamespace
    from robot_agent_brain.semantics.motion_evidence import motion_bindings
    text = "move it right five centimeters, then forward 3 millimetres"
    defs = [("op-1", "move it right five centimeters", "five centimeters", 5, "cm"),
            ("op-2", "forward 3 millimetres", "3 millimetres", 3, "mm")]
    def build(bad):
        ops = []
        for i, (identifier,clause,phrase,value,unit) in enumerate(defs):
            measure = dict(operation_id=identifier, field="distance_m", clause=clause, phrase=phrase, value=value, unit=unit)
            if bad and i == 1:
                measure[wrong] = {"unit":"m","operation_id":"op-1","clause":text}[wrong]
            ops.append(SimpleNamespace(operation="translate",measurement=MeasuredLength(**measure),
                                       operation_id=identifier,distance_m=None))
        return motion_bindings(text, ops, "operation")
    assert [r["distance_m"] for r in build(False).values()] == pytest.approx([.05,.003])
    with pytest.raises(ValueError):
        build(True)


@pytest.mark.parametrize("dialect", ["full","compact_v1"])
@pytest.mark.parametrize("text,phrase", [("Use the left arm to move the left apple five centimeters to the right","five centimeters"),
                                         ("用左臂把左边的苹果向右移五厘米","五厘米")])
def test_http_understanding_recovers_declared_role_selection_and_metric(dialect,text,phrase):
    from robot_agent_brain.models.qwen_http import QwenHTTPProvider
    from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
    from robot_agent_brain.models.understanding_wire import encode
    from robot_agent_brain.models.prompts import TASK_UNDERSTANDING_PROMPT
    from robot_agent_brain.models.understanding_wire import compact_prompt
    value = {"protocol_version":"task_understanding.v3","status":"accepted","turn_kind":"robot_task",
             "entities":[{"entity_id":"a","semantic_name":"apple","category":"fruit"}],
             "operations":[{"operation":"move","motion_direction":"right","target":"a","arm":"left","depends_on":[],
                            "measurement":{"operation_id":"op-1","field":"distance_m","value":5,
                                           "unit":"cm","phrase":phrase,"clause":text}}],
             "spatial_relations":[{"scope":"selection","subject":"a","relation":"leftmost"}]}
    value["relations"] = value.pop("spatial_relations")
    raw = encode(value) if dialect == "compact_v1" else value
    client = QwenHTTPProvider("http://fixture/v1","fixture",understanding_wire_format=dialect,
         transport=httpx.MockTransport(lambda _:httpx.Response(200,json={"choices":[{"finish_reason":"stop",
               "message":{"content":json.dumps(raw)}}]})))
    task = client.understand_turn(TaskUnderstandingRequest(instruction=text)).task_intent
    op, = task.operations
    assert (op.arm,op.motion_direction,op.distance_m) == ("left","right",.05)
    assert task.spatial_relations[0].relation == "leftmost"
    assert "millimetres" in compact_prompt(TASK_UNDERSTANDING_PROMPT)


@pytest.mark.parametrize("phrase,basis,accepted", [
    ("Put the apple 5 cm to the left of the tray", "center_to_center", False),
    ("Put the apple 5 cm to the left of the tray", "reference_boundary", True),
    ("放在托盘左侧5厘米，两物体外缘净距", "edge_to_edge", True),
    ("把球移到杯子右方，两个中心相隔5厘米", "center_to_center", True),
    ("把球放到杯子右侧，中心同样相隔5厘米", "center_to_center", True),
    ("把球移到杯子左方，让它们的边缘空出5厘米", "edge_to_edge", True),
    ("把球移到杯子左方，让它们的边缘空出5厘米", "reference_boundary", False),
])
def test_provider_cannot_choose_an_unrequested_landing_basis(phrase, basis, accepted):
    from types import SimpleNamespace
    from robot_agent_brain.contracts.measured_length import PlacementOffset
    from robot_agent_brain.semantics.motion_evidence import validate_landings
    units = "5厘米" if "厘米" in phrase else "5 cm"
    offset = PlacementOffset(basis=basis, measurement=dict(operation_id="op-1", field="placement_offset",
                             clause=phrase, phrase=units, value=5, unit="cm"))
    op = SimpleNamespace(operation_id="op-1", task_type="pick_and_place", placement_target=SimpleNamespace(offset=offset))
    turn = SimpleNamespace(status="accepted", scene_edit=None, task_intent=SimpleNamespace(operations=[op]))
    if accepted:
        validate_landings(turn, phrase)
        assert offset.basis_source == ("product_default" if basis == "reference_boundary" else "explicit")
    else:
        with pytest.raises(ValueError, match="placement_offset_basis_mismatch"):
            validate_landings(turn, phrase)


def test_edit_landing_provenance_survives_dialogue_revalidation():
    from types import SimpleNamespace
    from robot_agent_brain.contracts.turn import SceneEditIntent
    from robot_agent_brain.semantics.motion_evidence import validate_landings
    text = "把苹果挪到球左侧5厘米"
    goal = dict(relation="left_of", reference="ball", offset=dict(basis="reference_boundary",
        measurement=dict(operation_id="op-1", field="placement_offset", clause=text, phrase="5厘米", value=5, unit="cm")))
    op = SceneEditIntent(operation="move_relative", target="apple", placement_goal=goal)
    turn = SimpleNamespace(status="accepted", scene_edit=SimpleNamespace(operations=[op]), task_intent=None)
    validate_landings(turn, text)
    recovered = SceneEditIntent.model_validate(op.model_dump())
    assert recovered.placement_goal.offset == recovered.placement_offset
    assert recovered.placement_offset.basis_source == "product_default"


@pytest.mark.parametrize("word,basis", [("两者中心相隔五厘米","center_to_center"),
                                         ("两者边缘空出五厘米","edge_to_edge"),
                                         ("在杯子右侧五厘米",None),
                                         ("中心相隔三厘米，边缘相隔五厘米",None)])
@pytest.mark.parametrize("compact", [True, False])
def test_single_explicit_endpoint_requires_the_grounded_basis(word, basis, compact):
    from robot_agent_brain.models.request_schema import constrain_landing_basis
    from robot_agent_brain.models.understanding_wire import compact_schema
    from robot_agent_brain.models.task_understanding import task_understanding_v3_wire_schema
    schema = compact_schema() if compact else task_understanding_v3_wire_schema()
    constrain_landing_basis(schema, word, compact=compact)
    definition = schema["$defs"]["PlacementOffset"]
    key = "bs" if compact else "basis"
    assert definition["properties"][key].get("const") == basis
    assert (key in definition["required"]) == (basis is not None)
    if basis:
        measure = definition["properties"]["me" if compact else "measurement"]
        assert measure["properties"]["fd" if compact else "field"]["const"] == "placement_offset"
        assert measure["properties"]["qp" if compact else "phrase"]["const"] == "五厘米"
        assert measure["properties"]["vl" if compact else "value"]["const"] == 5


@pytest.mark.parametrize("direction,accepted", [("front", True), ("right", False)])
def test_collective_translation_binds_one_measure_to_distinct_subjects(direction, accepted):
    edit = SceneEditPlan(
        entities=[dict(entity_id=n, semantic_name=n, category="object") for n in ("pen", "mug")],
        operations=[SceneEditIntent(operation="translate", target=n, direction=d, distance_m=.03)
                    for n,d in [("pen","front"),("mug",direction)]])
    text = "把钢笔和杯子一起向前移动三厘米 [dialogue_ref_set=pen,mug]"
    if not accepted:
        with pytest.raises(ValueError, match="motion_clause_binding_ambiguous"):
            normalize_scene_motion(text, edit)
        return
    result = normalize_scene_motion(text, edit)
    assert [op.measurement.operation_id for op in result.operations] == ["op-1","op-2"]
    assert [op.distance_m for op in result.operations] == [.03,.03]


def test_separate_distance_qualifier_requires_offset_on_each_relative_edit_branch():
    from robot_agent_brain.models.request_schema import constrain_landing_basis
    from robot_agent_brain.models.understanding_wire import compact_schema
    schema = compact_schema()
    constrain_landing_basis(schema, "在圆柱左边增加方块，两者中心相隔五厘米", compact=True)
    edits = [b for b in schema["$defs"]["SceneEditIntent"]["anyOf"]
             if b["properties"]["op"].get("const") in {"move_relative", "add"}]
    assert edits and all({"pe", "rl", "rf"} <= set(b["required"]) for b in edits)
    assert all("pe" in b["properties"] for b in edits)


def test_whole_clause_measure_may_include_leading_sequence_connective():
    text = "接着把笔和杯子一起向右移五厘米"
    entities = [dict(entity_id=n, semantic_name=n, category="object") for n in ("pen","mug")]
    edit = SceneEditPlan(entities=entities, operations=[
        SceneEditIntent(operation="translate", target=n, direction="right", measurement={
            "operation_id": f"op-{i}", "field":"distance_m", "value":5, "unit":"cm",
            "clause":text, "phrase":"五厘米"}) for i,n in enumerate(("pen","mug"),1)])
    assert [op.distance_m for op in normalize_scene_motion(text, edit).operations] == [.05,.05]


def test_stroke_distances_stay_bound_to_their_own_operations():
    from robot_agent_brain.models.task_understanding import RobotOperationWire
    from robot_agent_brain.semantics.motion_evidence import motion_bindings
    ops = [RobotOperationWire(operation=kind, target="drawer") for kind in ("open", "close")]
    bound = motion_bindings("拉开抽屉5厘米，然后推回抽屉", ops, "operation")
    assert bound == {0: {"distance_m": .05}}
    with pytest.raises(ValueError, match="motion_distance_evidence_missing"):
        motion_bindings("推回抽屉", [ops[1].model_copy(update={"distance_m": .16})], "operation")
