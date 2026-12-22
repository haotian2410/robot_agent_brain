"""Contract tests for the isolated split/route/understand boundary."""
import json
from robot_agent_brain.models.fusion_roles import VERSION as ROLE_VERSION
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator, ValidationError

from robot_agent_brain.contracts.decomposition import SubtaskKind
from robot_agent_brain.models.fusion_router import DecisionRouter, RouteError, protect_actions
from robot_agent_brain.models.qwen_http import QwenHTTPProvider, QwenProviderError
from robot_agent_brain.models.task_decomposition import TaskDecompositionRequest, execution_segments
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest


def test_catalog_type_survives_misleading_legacy_scene_label():
    from types import SimpleNamespace
    from robot_agent_brain.pipeline import BrainPipeline
    from robot_agent_brain.contracts.task_intent import Operation, TaskIntent
    from robot_agent_brain.scene.component_access import SceneIndex
    from robot_agent_brain.scene.user_feedback import _scene_contains_entity
    from test_query_scene_continuity import supported_scene, entity

    scene = supported_scene()
    index = SceneIndex(scene)
    for obj in scene.objects:
        index.component(obj.object_id_in_scene, "MetadataRef").properties["type"] = "model"
    original = scene.model_dump()
    def resolve(ref, kind=None, **kw):
        return SimpleNamespace(semantic_name=("table", "pear", "banana")[int(ref[-1])-1], tags=[])
    assets = SimpleNamespace(typed_namespaces=True, resolve=resolve)
    pipeline = BrainPipeline(None, assets)
    table = pipeline._understanding_scene_context(scene)["objects"]
    assert table[1]["semantic_name"] == "pear"
    from robot_agent_brain.session.dialogue_state import DialogueState
    focus = DialogueState(last_entity_id=1)
    assert focus.contextualize("移动它", scene, assets=assets).endswith("[dialogue_ref=pear]")
    assert not _scene_contains_entity(scene, "apple", assets)
    intent = TaskIntent(instruction="Pick up the pear", entities=[entity("pear")],
                        operations=[Operation(operation_id="op-1", task_type="grasp", target="pear")])
    grounded = pipeline.grounder.ground(intent, scene)
    for task in (grounded, pipeline.expander.expand(grounded, scene)):
        assert task.entities[0].scene_object_id == 1
        assert task.entities[0].semantic_name == "pear"
    assert scene.model_dump() == original


def test_optional_scene_fields_survive_checkpoint_without_mutating_digest():
    from robot_agent_brain.contracts.scene import SceneConfig
    transform = {"component_type":"Transform","properties":{}}
    semantic = {"component_type":"Semantic","properties":{"semantic_name":"new_model"}}
    raw = {"scene_schema_version":1, "objects":[{"object_id_in_scene":57,
            "object_name_in_scene":"Custom", "components":[transform, semantic]}]}
    config = SceneConfig.model_validate(raw)
    restored = SceneConfig.model_validate_json(config.model_dump_json())
    assert restored.raw_document()["objects"] == raw["objects"]
    for component, field in ((transform, "parent"), (semantic, "support")):
        component["properties"][field] = 1234
        with pytest.raises(ValueError, match=f"scene_{field}_invalid"):
            SceneConfig.model_validate(raw)
        del component["properties"][field]


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("text,allow_center", [
    ("在托盘右边加一支笔", False),
    ("左侧再加个球，然后在正中央放一个杯子", True),
    ("Add a box and move the ball to its left.", False),
    ("Add a box in the centre and move the ball to its left.", True),
])
def test_direction_is_not_permission_to_force_the_center(compact, text, allow_center):
    p, _ = provider(compact=compact)
    schema = p.build_understanding_request(TaskUnderstandingRequest(
        instruction=text, route_hint="scene_edit")).schema
    defs = schema["$defs"]
    Draft202012Validator.check_schema(schema)
    assert ("center" in str(defs["PlacementGoal"])) == allow_center
    assert "left_half" in str(defs["PlacementGoal"])
    for branch in defs["SceneEditIntent"].get("anyOf", [defs["SceneEditIntent"]]):
        for key in ("rg","ph","placement_region","placement_hint"):
            if key in branch["properties"] and not allow_center:
                assert "center" not in str(branch["properties"][key])


@pytest.mark.parametrize("compact", [True, False])
def test_unspecified_table_position_is_not_a_regional_request(compact):
    p, _ = provider(compact=compact)
    def rules(text):
        schema = p.build_understanding_request(TaskUnderstandingRequest(
            instruction=text, route_hint="scene_edit")).schema
        Draft202012Validator.check_schema(schema)
        defs = schema["$defs"]
        intent = defs["SceneEditIntent"]
        values = [branch["properties"] for branch in intent.get("anyOf", [intent])]
        return (any("right_half" in str(v.get("rg" if compact else "placement_region")) for v in values),
                "right_half" in str(defs["PlacementGoal"]),
                any("touching" in str(v.get("ph" if compact else "placement_hint")) for v in values))
    for text in ("最后新增两个积木", "And then add two green mugs.", "把小盒子放进托盘里"):
        assert rules(text) == (False, False, False)
    for text in ("在桌子正中加一只盘子", "在桌面后方加两个水果", "Add a block in the top-left corner"):
        assert rules(text) == (not compact, True, False)
    assert rules("再加一个盒子紧贴原来的盒子") == (False, False, True)


@pytest.mark.parametrize("compact", [True, False])
def test_placement_measurement_requires_text_evidence(compact):
    p, _ = provider(compact=compact)
    def make(text):
        return p.build_understanding_request(TaskUnderstandingRequest(
            instruction=text, route_hint="scene_edit")).schema
    ref = "#/$defs/PlacementOffset"
    assert ref not in json.dumps(make("在球旁边加个杯子。"))
    assert ref in json.dumps(make("在球左边 2 cm 加个杯子。"))
    assert ref not in json.dumps(make("Add a cup to the right of the ball."))


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("text,annotation,phrase", [
    ("再把它向右移动5厘米", "[dialogue_ref=pear]", "5厘米"),
    ("Move them left 32 mm", "[dialogue_ref_set=bolt,tube]", "32 mm"),
    ("往前挪动另一个 2cm", "[dialogue_exclude=brush]", "2cm"),
])
def test_measurements_only_quote_user_words(compact, text, annotation, phrase):
    p, _ = provider(compact=compact)
    request = TaskUnderstandingRequest(instruction=text + " " + annotation, route_hint="scene_edit")
    stage = p.build_understanding_request(request)
    content = json.loads(stage.user_content)
    assert content["instruction"] == text
    assert content["scene_context"]["dialogue_annotation"] == annotation
    assert "dialogue_annotation" not in request.scene_context
    if compact:
        assert stage.schema["$defs"]["MeasuredLength"] == {"type":"string","enum":[phrase]}
        return
    props = stage.schema["$defs"]["MeasuredLength"]["properties"]
    cites = props["cs" if compact else "clause"]["enum"]
    assert text in cites and all(c in text for c in cites)
    assert props["qp" if compact else "phrase"]["enum"] == [phrase]


def fake(value):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(value, ensure_ascii=False)},
                                                  "finish_reason": "stop"}]})


def provider(*responses, compact=True, root=None):
    requests = []
    replies = iter(responses)

    def handler(request):
        requests.append(json.loads(request.content))
        return fake(next(replies))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    p = QwenHTTPProvider("http://localhost:8080/v1", "test", client=client, fusion_evidence_dir=root,
                         understanding_wire_format="compact_v1" if compact else "full",
                         fusion_router_url="http://127.0.0.1:8101/v1")
    p.fusion_router.client = client
    return p, requests


def test_recovery_and_queued_goals_share_one_decision_without_reclassifying_frozen_steps():
    from types import SimpleNamespace
    from robot_agent_brain.pipeline import BrainPipeline
    from robot_agent_brain.web.service import AgentService
    from robot_agent_brain.session.conversation_memory import StepLedgerEntry

    command = "拿起左边的球"
    more = ["另外把杯子改成红色", "还有多少个盒子？"]
    messages = [command, *more]
    p, calls = provider(*[{"steps": [{"instruction": text}]} for text in messages], {"r":"1R2E3Q"})
    pipeline = object.__new__(BrainPipeline)
    pipeline.understanding = p
    records = [StepLedgerEntry(step_id=f"step-{i}", original_step_index=i, route_hint=kind,
                instruction=text,status=status) for i,(text,kind,status) in enumerate([
                    ("增加一个球", "scene_edit", "committed"),
                    ("拿起球", "robot_task", "clarification"),
                    ("桌面还有几个球", "scene_query", "not_run")],1)]
    memory = SimpleNamespace(goals=SimpleNamespace(queued_goals=more),
                             active_failure_chain=SimpleNamespace(step_ledger=records))
    ctx = {"resume":True}
    session = SimpleNamespace(pipeline=pipeline,conversation_memory=memory,fusion_context=ctx)
    req = SimpleNamespace(change_kind="scene_edit",command=command)
    result = AgentService.decomposition(None,req,session)
    assert ctx["consumed_queue"] and ctx["repaired_step"] == 2
    assert [s.instruction for s in result] == ["增加一个球",command,"桌面还有几个球",*more]
    assert len(calls) == 4
    assert [json.loads(c["messages"][1]["content"]) for c in calls[:-1]] == [
        {"instruction":text} for text in messages]
    assert [d["原句"] for d in json.loads(calls[-1]["messages"][1]["content"]).values()] == messages
    assert [page["source_message"] for page in p.last_decomposition_pages] == [1,2,3]
    assert more == memory.goals.queued_goals   # consumed only on finalizing the turn


def test_a_question_in_a_deferred_message_prevents_all_dispatch():
    from robot_agent_brain.models.task_decomposition import DecompositionClarification
    p, calls = provider({"steps":[{"instruction":"Pick up the blue marker"}]},
                        {"question":"Where should it go?"})
    with pytest.raises(DecompositionClarification):
        p.decompose_group([TaskDecompositionRequest(instruction=t)
                           for t in ["Pick up the blue marker", "and then put it there"]])
    assert len(calls)==2 and not p.fusion_router.calls


@pytest.mark.parametrize("count", [1, 6, 7, 12])
@pytest.mark.parametrize("english", [False, True])
def test_split_only_then_route_all(count, english, tmp_path):
    clauses = [(f"Pick item {i}" if english else f"抓起物体{i}") for i in range(1, count + 1)]
    chunks = [{"steps": [{"instruction": s} for s in clauses[i:i+3]]} for i in range(0, count, 3)]
    labels = {"r": "".join(f"{i+1}R" for i in range(count))}
    p, requests = provider(*chunks, labels, root=tmp_path)
    text = (" and then " if english else "然后").join(clauses)
    plan = p.decompose(TaskDecompositionRequest(instruction=text,
        original_instruction="private_scene", scene_context={"object_ids": ["private_scene"]}))
    assert "private_scene" not in json.dumps(requests)
    assert len(requests) == len(chunks) + 1
    assert all("kind" not in json.dumps(x["response_format"]) for x in requests[:-1])
    assert [step.instruction for step in plan.steps] == clauses
    inputs = json.loads(requests[-1]["messages"][1]["content"])
    assert [row["原句"] for row in inputs.values()] == clauses
    schema = requests[-1]["response_format"]["json_schema"]["schema"]
    Draft202012Validator(schema).validate(labels)
    # The hints cannot force a label. All choices remain valid on the wire.
    Draft202012Validator(schema).validate({"r": labels["r"].replace("R", "E")})
    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate({"r": labels["r"].replace("1R", "0R", 1)})
    assert len(execution_segments(plan.steps)[0]) == 1
    assert len(list(tmp_path.glob("*/*.json"))) == len(requests)
    spans = [s for page in p.last_decomposition_pages for s in page["steps"]]
    assert [text[s["start"]:s["end"]] for s in spans] == clauses


def test_preserving_a_reference_is_not_an_extra_operation():
    first="把摆件挪到量杯左边"
    no_change="量杯保持不动"
    text=first+"，"+no_change
    p, reqs = provider({"steps":[{"instruction":first},{"instruction":no_change}]}, {"r":"1E"})
    plan=p.decompose(TaskDecompositionRequest(instruction=text))
    assert len(reqs)==2 and len(plan.steps)==1 and plan.steps[0].instruction==text
    assert len(p.fusion_router.calls)==1


@pytest.mark.parametrize("first,modifier", [
    ("把最高的玩具改成紫色", "若是一样高，先问我选哪件"),
    ("Color the tallest one pink", "if you cannot tell which one, ask me first"),
    ("Change the nearest cup to green", "ask me first if they are tied"),
    ("Move the ruler behind the plate", "leaving the plate in place"),
    ("Turn the frame", "keeping the blocks unchanged"),
])
def test_selection_confirmation_guards_its_action(first, modifier):
    text = first + ", " + modifier
    p, reqs = provider({"steps": [{"instruction": first}, {"instruction": modifier}]}, {"r": "1E"})
    task = p.decompose(TaskDecompositionRequest(instruction=text))
    assert [(step.kind.value, step.instruction) for step in task.steps] == [("scene_edit", text)]
    assert len(reqs) == 2
    assert len(p.fusion_router.calls) == 1
    assert p.fusion_router.calls[0]["guard_status"] == "passed"


def test_layout_material_and_instruction_cannot_authorize_the_arm():
    for phrase in ("放成几排，有多少用多少", "拼一个字形，颜色还是用红色",
                   "Place a cluster of objects in each corner", "How about arranging them in a square?"):
        protect_actions([phrase], ["scene_layout"])
        with pytest.raises(RouteError):
            protect_actions([phrase], ["robot_task"])


@pytest.mark.parametrize("utterance", [
    "我想要之前放下物体的坐标", "请提供上一次开门的角度", "我问的是刚才机械臂移动的距离",
    "I need the distance the arm traveled last time.",
    "Please give me the result of the previous lift.",
    "I want the time it took to close the door earlier.",
])
def test_history_as_subject_cannot_dispatch(utterance):
    protect_actions([utterance], [SubtaskKind.SCENE_QUERY])
    for route in (SubtaskKind.ROBOT_TASK, SubtaskKind.SCENE_EDIT, SubtaskKind.SCENE_LAYOUT):
        with pytest.raises(RouteError, match="router_read_conflict"):
            protect_actions([utterance], [route])


@pytest.mark.parametrize("utterance", [
    "把刚刚放下的物体再拿起来", "再把门拉开上次的距离", "拿住这个别松", "抓住它不要松手",
    "I need you to put it in its previous position.",
    "Pull the drawer the same distance as the last time.",
])
def test_measured_parameter_does_not_mask_action(utterance):
    protect_actions([utterance], [SubtaskKind.ROBOT_TASK])


@pytest.mark.parametrize("text,route", [
    ("把已经摆好的零件装进袋子", "robot_task"),
    ("把分好的文具分给两个收纳盒", "robot_task"),
    ("Set the drawing down on a table.", "robot_task"),
    ("Set the drawing scale to 2", "scene_edit"),
    ("移除蓝色的几何体", "scene_edit"),
    ("What was the angle when you last opened the panel?", "scene_query"),
    ("取一个箱子，如果找不到该拿哪个就问我", "robot_task"),
    ("Move the pieces, ask me if you need a count", "scene_edit"),
])
def test_action_accepts_head_verb_with_modifiers(text, route):
    protect_actions([text], [route])
    if route != "robot_task":
        with pytest.raises(RouteError):
            protect_actions([text], ["robot_task"])


def test_unspecified_delivery_outside_tabletop_does_not_authorize_motion():
    with pytest.raises(RouteError):
        protect_actions(["把分好的文具发给同学"], ["robot_task"])


@pytest.mark.parametrize("text", [
    "把调料罐并排放在左上方",
    "将铅笔呈扇形摆开",
    "把四根木条各摆在四个角",
    "Place these beads in a semicircle along the edge.",
    "Organise the tools into three separate groups.",
    "Can you tell if the tool is still inside the box?",
    "把书往右推了几厘米？",
])
def test_group_geometry_or_an_observation_does_not_authorize_a_pick(text):
    with pytest.raises(RouteError):
        protect_actions([text], [SubtaskKind.ROBOT_TASK])


@pytest.mark.parametrize("text", [
    "把已经并排的碗放到柜子上", "握住圆形的把手", "把纸杯往前推几厘米",
    "把刚移到窗边的瓶盖拿起来", "拿着左边那个别放", "捏住最小的那张卡片",
    "Put it in the square bin.", "Hand me what you're holding.",
    "Gently lift what is lying on the blue tray.",
])
def test_a_relative_clause_or_shape_adjective_is_not_a_new_goal(text):
    protect_actions([text], [SubtaskKind.ROBOT_TASK])


@pytest.mark.parametrize("text", [
    "帮我清点有几样没收到柜子里的物品", "帮忙解释一下上次开门为什么失败",
    "你前面说的那个动作执行完了没有", "刚才拿起来了没", "左臂拿杯子的动作完成了吗？",
    "Could you explain why the arm dropped it?", "Please report the number picked up so far.",
    "数一数所有没拿起来的积木", "报一下抓过的物品数量",
])
def test_a_status_request_cannot_authorize_motion_even_if_it_mentions_a_target(text):
    protect_actions([text], [SubtaskKind.SCENE_QUERY])
    with pytest.raises(RouteError):
        protect_actions([text], [SubtaskKind.ROBOT_TASK])


@pytest.mark.parametrize("text", [
    "把窗户打开的那个模型往左移 8 厘米", "删掉所有没关好的门",
    "Give the object in the upper right a quarter turn around Y.",
])
def test_an_edit_can_reference_a_previous_robot_action(text):
    protect_actions([text], [SubtaskKind.SCENE_EDIT])
    with pytest.raises(RouteError):
        protect_actions([text], [SubtaskKind.ROBOT_TASK])


@pytest.mark.parametrize("text", ["留在原地。", "Keep the nearest one in place", "蓝色的保持不动"])
def test_preservation_alone_does_not_authorize_mutation(text):
    for kind in ("scene_edit", "scene_layout", "robot_task"):
        with pytest.raises(RouteError, match="router_action_missing"):
            protect_actions([text], [kind])


@pytest.mark.parametrize("text", ["放回原位", "把门推回原位", "最后把杯子放回原位。"])
def test_returning_to_the_original_position_is_an_action(text):
    from robot_agent_brain.models.task_decomposition import isolated_constraint
    assert not isolated_constraint(text)
    protect_actions([text], ["robot_task"])


@pytest.mark.parametrize("utterance", [
    "Place a new pencil on my desk", "Put two new bins on the left.", "放个新杯子在左侧",
    "请在右边摆一些新的瓶子", "Put another brand new glass on the table",
])
def test_introducing_new_objects_cannot_authorize_motion(utterance):
    protect_actions([utterance], [SubtaskKind.SCENE_EDIT])
    with pytest.raises(RouteError):
        protect_actions([utterance], [SubtaskKind.ROBOT_TASK])


@pytest.mark.parametrize("utterance", [
    "Place the new pencil in the cup", "Put my new pens in the drawer.", "把那个新的杯子放回去",
    "把对齐的笔放入盒子", "帮我拿把尺，哪种都行", "握在手里别松开",
])
def test_existing_or_free_choice_does_not_introduce_new_objects(utterance):
    protect_actions([utterance], [SubtaskKind.ROBOT_TASK])



def test_partial_does_not_route_or_dispatch():
    p, requests = provider(*[{"steps": [{"instruction": "Add a ball"}]}] * 3)
    with pytest.raises(QwenProviderError, match="decomposition_source"):
        p.decompose(TaskDecompositionRequest(instruction="Add a ball and move it left"))
    assert len(requests) == 3 and not p.fusion_router.calls


@pytest.mark.parametrize("result", [[], None, 1, True, {"s1": "Q", "s2": "E"}, "Q", "1Q", "0Q1E",
                                    "2E1Q", "1Q1E", "1Q3E", "1Q2?", "1Q2E3R", "1Q2X", "1Q2E\n"])
def test_incomplete_router_decision_never_lands(result):
    p, _ = provider({"r": result})
    with pytest.raises(RouteError):
        p.fusion_router.decide(["Count apples", "Move the cup"])


def test_conflicting_or_repeated_ids_never_authorize_a_second_decision():
    def duplicate(_request):
        raw = '{"r":"1Q2E","r":"1Q2R"}'
        return httpx.Response(200, json={"choices": [
            {"message": {"content": raw}, "finish_reason": "stop"}]})
    with httpx.Client(transport=httpx.MockTransport(duplicate)) as client:
        router = DecisionRouter("http://localhost:8101/v1", "test", client=client)
        with pytest.raises(RouteError, match="alignment"):
            router.decide(["Count apples", "Move the cup"])
        assert router.calls[0]["status"] == "failed"
        with pytest.raises(RouteError, match="invalid_routing_input"):
            router.decide([])
        assert router.payload is None and not router.calls and router.raw is None


@pytest.mark.parametrize("output,expected", [
    ({"data": [{"id": "selected"}]}, "ready"),
    ({"data": [{"id": "other"}]}, "model_not_found"),
    ({"error": "unavailable"}, "unavailable"),
])
def test_optional_router_health_never_sends_a_task(output, expected):
    from robot_agent_brain.web.service import AgentService
    def status(req):
        assert req.method == "GET" and req.url.path == "/v1/models"
        return httpx.Response(200, json=output)
    service = object.__new__(AgentService)
    with httpx.Client(transport=httpx.MockTransport(status)) as client:
        service.probe_client = client
        router = DecisionRouter("http://127.0.0.1:8101/v1", "selected")
        result = service._probe_decision(router)
        assert result == {"decision_router": {"model": "selected", "status": expected}}


def test_local_router_and_false_motion_fence():
    with pytest.raises(ValueError):
        DecisionRouter("https://outside.invalid/v1", "external")
    for statement in ("向右移动两厘米", "Delete the red object", "Which object did you pick?", "排成一行"):
        with pytest.raises(RouteError):
            protect_actions([statement], [SubtaskKind.ROBOT_TASK])
    protect_actions(["把它放到盒子里"], [SubtaskKind.ROBOT_TASK])


@pytest.mark.parametrize("text",[
    "不要操作机械臂，只修改物体颜色", "不用夹爪，把篮子移开",
    "Without using the robot arm, move the nearest block", "Do not use the robot to open it",
    "刚才有没有把东西拿走", "Did you pick up the box?", "How many pencils did the arm take?",
    "请问夹爪抓住几个方块了？", "Put the pieces into two parallel rows",
])
def test_motion_ambiguous_or_excluded_cannot_be_dispatched(text):
    with pytest.raises(RouteError):
        protect_actions([text],[SubtaskKind.ROBOT_TASK])


@pytest.mark.parametrize("text", [
    "只要报告挡板的位置，无需拉开", "我想了解现在的抓取结果", "不必按下开关，我想知道它的状态",
    "柜子里还有可以拿出来的工具吗？", "Are there boxes I can put on the shelf?",
    "场景里有能让机器人打开的容器吗？", "Do we have any blocks to pick up?",
    "我只想知道杯子能不能拿，别动手", "I want to know which items you could put away",
    "Only describe the open doors, don't close any", "Let me know which grip you used",
])
def test_inquiry_with_an_action_is_still_read_only(text):
    protect_actions([text], [SubtaskKind.SCENE_QUERY])
    for operation in (SubtaskKind.ROBOT_TASK, SubtaskKind.SCENE_EDIT, SubtaskKind.SCENE_LAYOUT):
        with pytest.raises(RouteError):
            protect_actions([text], [operation])


@pytest.mark.parametrize("text",[
    "无需开门", "不要再拿杯子", "不用把手里的东西放下", "先别动机器人", "别把东西递给我",
    "Don't actually lift that", "No need to press the button", "Without opening the lid",
    "Please never switch on the robot", "Don't physically touch the lever"
])
def test_negated_operations_cannot_authorize_motion(text):
    with pytest.raises(RouteError):
        protect_actions([text], [SubtaskKind.ROBOT_TASK])


def test_all_labeled_edits_queries_and_layouts_reject_false_motion_even_if_model_is_wrong():
    suite=Path(__file__).resolve().parents[1]/"examples/fusion_v2"
    for path in sorted(suite.glob("route_*.txt")):
        for row in path.read_text().splitlines():
            if row.startswith("["):
                target=row[1:-1]
                continue
            for command in row.split("|"):
                if target!="robot_task":
                    with pytest.raises(RouteError):
                        protect_actions([command],[SubtaskKind.ROBOT_TASK])
                if path.stem in {"route_labels","route_unseen","route_blind","route_evaluation"}:
                    protect_actions([command],[target])


@pytest.mark.parametrize("compact", [True, False])
def test_robot_envelope_invariance_and_closed_domains(compact):
    p, _ = provider(compact=compact)
    q = TaskUnderstandingRequest(instruction="把那个杯子放在盘子旁边", route_hint="robot_task",
                                 task_memory=["把杯子改蓝"])
    left = p.build_understanding_request(q)
    hidden = {"objects": [{"name": "PRIVATE", "position": [1,2,3]}], "robot_mode": "PRIVATE",
              "focus": {"PRIVATE": 12}, "task_recipes": {"PRIVATE": "x"}}
    p.asset_catalog_prompt = "PRIVATE"
    p.asset_catalog_sha256 = "PRIVATE"
    p.asset_catalog_snapshot = type("Bad", (), {"revision": "PRIVATE"})()
    right = p.build_understanding_request(q.model_copy(update={"scene_context": hidden,
                                    "layout_operation_hint": "rearrange", "layout_order_only": True}))
    assert left.payload("test") == right.payload("test")
    assert "PRIVATE" not in json.dumps(right.payload("test"))
    assert set(json.loads(right.content)) == {"instruction", "task_memory"}
    assert "SceneEditIntent" not in right.schema["$defs"]
    p.asset_catalog_snapshot = None
    for route in SubtaskKind:
        part = p.build_understanding_request(q.model_copy(update={"route_hint": route}))
        Draft202012Validator.check_schema(part.schema)
        options = part.schema["anyOf"]
        assert all(opt["properties"]["k" if compact else "turn_kind"]["const"] == route for opt in options)
        wrong = ({"k": "robot_task", "v": ROLE_VERSION, "q": "?", "s": "clarification_required"}
                 if compact else {"turn_kind": "robot_task", "status": "clarification_required",
                                  "protocol_version": "task_understanding.v3.1", "clarification_question": "?"})
        if route != "robot_task":
            with pytest.raises(ValidationError):
                Draft202012Validator(part.schema).validate(wrong)


def test_foreign_accepted_payload_rejected_before_legacy_normalization():
    p, calls = provider({"v": ROLE_VERSION, "s": "accepted", "k": "scene_edit", "se": {}})
    p.asset_catalog_sha256 = "unrelated_to_robot"
    with pytest.raises(QwenProviderError) as error:
        p.understand_turn(TaskUnderstandingRequest(instruction="Pick the cup", route_hint="robot_task"))
    assert error.value.code == "provider_output_schema_invalid" and len(calls) == 1
    assert p.calls[-1]["understanding_domain"] == "robot_task"
    assert "asset_catalog_sha256" not in p.calls[-1]


@pytest.mark.parametrize("text,expected", [
    ("用左手拿起红球。", ["left"]), ("请右手抓取积木", ["right"]),
    ("左臂拿瓶子；然后右手拿杯子", ["left", "right"]),
    ("Pick up the book with your right hand.", ["right"]),
    ("Use the left arm to lift the box.", ["left"]),
    ("右手边的苹果放到左手边的篮子里", []),
    ("Pick the object on the right hand side.", []),
    ("左手拿着的杯子是什么颜色？", []), ("不要用左手抓", [])])
def test_explicit_actors_are_not_spatial_selectors(text, expected):
    from robot_agent_brain.models.literal_evidence import ClauseLiterals
    assert list(ClauseLiterals(text).actors) == expected


def test_wrong_hand_order_requires_repair_without_mutating_output():
    from robot_agent_brain.models.understanding_wire import FIELDS
    key = FIELDS["arm"]
    def answer(first, second):
        return {"v": ROLE_VERSION, "s": "accepted", "k": "robot_task",
                "e": [{"id": n, "n": n, "c": "fruit", "al":[v], "ct": 1}
                      for n, v in [("lemon","柠檬"), ("pear","梨")]],
                "o": [{"op": "grasp", "t": "lemon", "dp": [], key: first},
                      {"op": "grasp", "t": "pear", "dp": ["op-1"], key: second}]}
    p, calls = provider(answer("right", "left"), answer("left", "right"))
    turn = p.understand_turn(TaskUnderstandingRequest(
        instruction="左手拿柠檬；然后右手拿梨", route_hint="robot_task"))
    assert len(calls) == 2
    assert [op.arm for op in turn.task_intent.operations] == ["left", "right"]
