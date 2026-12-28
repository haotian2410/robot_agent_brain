"""Confirmations, unexecuted plans and continuation scopes stay independent."""
from copy import deepcopy
from types import SimpleNamespace as Obj

import pytest

from robot_agent_brain.contracts.decomposition import Subtask
from robot_agent_brain.contracts.scene import SceneConfig
from robot_agent_brain.contracts.task_intent import TaskEntity, TaskIntent, Operation
from robot_agent_brain.models.failure_context import FollowUp
from robot_agent_brain.models.failure_context import OrderedRevision
from robot_agent_brain.models.fusion_domains import validate_resume
from robot_agent_brain.semantics.robot_language_binding import bind_confirmed_hands
from robot_agent_brain.session.conversation_memory import ConversationMemory, StepLedgerEntry
from robot_agent_brain.session.fusion_memory import GoalMemory, needs_follow_up
from robot_agent_brain.web.service import AgentService
from test_component_runtime import object_


def test_last_planned_step_does_not_get_completed_by_a_prior_edit(tmp_path, monkeypatch, request):
    from test_composite_orchestrator import Split, ARM_STEPS, LEFT, place_on_table, walk
    monkeypatch.setattr(Split, "fusion_router", object(), raising=False)
    walked = walk(tmp_path, ARM_STEPS[:2], [LEFT, place_on_table()],
                  "先把苹果向左移动10厘米，然后把苹果放到桌面上")
    request.addfinalizer(walked.service.tasks.close)
    assert walked.result["outcome"] == "plan_ready"
    assert walked.result["executed"] is False
    assert "只生成了计划" in walked.result["reply"]
    goals = walked.session.conversation_memory.goals
    assert goals.lifecycle == "planned"
    assert goals.remaining == [ARM_STEPS[1][1]]
    assert goals.confirmed.completed_steps == ["step-1"]
    assert not goals.confirmed.control_run_ids


def grasp_session():
    from robot_agent_brain.session.execution_checkpoint import bind
    world = {"scene_id": 3, "scene_version": 9, "objects": [
        {"object_id_in_scene": i, "components": [
            {"component_type": "Transform", "properties": {"parent": (0 if i == 1 else None)}},
            {"component_type": ("RobotDriver" if i in (1, 2) else "MeshRenderer"),"properties": {}}]}
        for i in range(5)]}
    snapshot = dict(schema_version=1, source_request_id="pick-one", source_scene_id=3,
                    robot_object_id=1, gripper_object_id=2, held_object_id=3,
                    confirmation={"confirmed": True})
    return Obj(scene=world, fusion_context={}, sync_state="synchronized", holding_object=3,
               holding_by_arm={}, pending_execution_request=None,
               execution_checkpoint=bind(snapshot,world,"pick-one",3))


def test_grasp_can_continue_only_from_the_committed_run():
    from robot_agent_brain.session.execution_checkpoint import for_dispatch, after_local_edit
    s = grasp_session()
    e = dict(request_id="pick-one", writeback_status="committed", holding_object=3)
    assert AgentService._can_continue_grasp(s,e)
    for change in (dict(request_id="other"), dict(holding_object=4), dict(writeback_status="unknown")):
        assert not AgentService._can_continue_grasp(s,{**e,**change})
    snapshot = for_dispatch(s)
    candidate = deepcopy(s.scene)
    candidate["scene_version"] += 1
    candidate["objects"][4]["components"][1]["properties"]["forceOverrideColor"] = [0,0,1,1]
    envelope = after_local_edit(s,candidate)
    assert for_dispatch(s) == snapshot
    s.scene = candidate
    with pytest.raises(ValueError, match="GRASP_RESTORE_FAILED"):
        for_dispatch(s)
    s.execution_checkpoint = envelope
    assert for_dispatch(s) == snapshot


@pytest.mark.parametrize("reason", ["scene","stale","held","parent","joint","extra","missing","unconfirmed"])
def test_grasp_continuation_rejects_identity_or_dynamic_state_changes(reason):
    from robot_agent_brain.session.execution_checkpoint import after_local_edit
    s = grasp_session()
    candidate = deepcopy(s.scene)
    if reason=="stale":
        s.scene["scene_version"] += 1
    elif reason=="scene":
        candidate["scene_id"] += 1
    elif reason in {"held","parent","joint","extra"}:
        i = dict(held=3,parent=0,joint=1,extra=4)[reason]
        candidate["objects"][i]["components"].append({"component_type":"RobotDriver","properties":{}})
    elif reason=="missing":
        s.execution_checkpoint = None
    else:
        s.execution_checkpoint["snapshot"]["confirmation"]["confirmed"]=False
    before = deepcopy(s.execution_checkpoint)
    with pytest.raises(ValueError,match="GRASP_RESTORE_FAILED|held_object_conflict"):
        after_local_edit(s,candidate)
    assert s.execution_checkpoint == before


def test_order_changes_only_the_order_of_complete_actions():
    actions=["将第一件放在架子右边", "把第二件放在桌上", "关上柜门"]
    proposed = OrderedRevision(original_actions=actions, new_order=[2,1,3], question="")
    revised = proposed.as_follow_up(english=False)
    assert revised.intent == "revise"
    assert revised.instruction == "把第二件放在桌上，然后将第一件放在架子右边，然后关上柜门"
    for order in ([], [1,3], [2,2,3], [0,1,2], [True,2,3], [1,2,3,4]):
        with pytest.raises(ValueError):
            OrderedRevision(original_actions=actions, new_order=order, question="")
    ask = OrderedRevision(original_actions=[], new_order=[], question="Which one goes first?")
    assert ask.as_follow_up(english=True).intent == "ask"


def session():
    scene = SceneConfig(scene_schema_version=1, scene_id=13, scene_version=4, scene_name="Desk",
        objects=[object_(5, "cup", position=(.12, .13, .18)), object_(7, "box")])
    return Obj(scene=scene, sync_state="synchronized", pending_execution_request=None,
        fusion_context={}, dialogue=Obj(last_entity_ids=[5]),
        arm_states=None, holding_by_arm={}, holding_object=None,
        conversation_memory=ConversationMemory())


def turn(name="web-1", command="把杯子放进盒子", outcome="plan_ready", **kw):
    return Obj(turn_id=name, raw_user_text=command, effective_instruction=command, final_outcome=outcome,
        final_error_code=None, step_ledger=kw.get("steps", []), executed=False,
        recovery_evidence=kw.get("evidence"), scene_after={"digest":"immutable"})


def completed_edit():
    s = session()
    g = s.conversation_memory.goals
    g.record(s, turn(command="把长条移到罐子后方", outcome="scene_updated"),
             {"turn_kind": "scene_edit"}, uncertain=False)
    s.conversation_memory.goals = GoalMemory.model_validate_json(g.model_dump_json())
    s.fusion_context.clear()
    return s


def confirmed_pair(*, accepted=True, uncertain=False, executed=False, steps=()):
    from robot_agent_brain.session.fusion_memory import RelativeEdit
    from robot_agent_brain.web.protocol import digest
    s = session()
    scene = s.scene
    movement = Obj(operation="move_relative", target="one", reference="other",
                   relation="right_of", placement_offset=None)
    parsed = Obj(scene_edit=Obj(operations=[movement], scene_basis="current",
                 entities=[Obj(entity_id="one"), Obj(entity_id="other")]), asset_catalog_revision="r1")
    result = Obj(edit_bindings={"one": [5], "other": [7]}, scene_patch=object(), focus_object_ids=[5])
    s.fusion_context["placement"] = RelativeEdit.from_result(parsed, result)
    record = turn(command="Move the cup to the right of the box", outcome="scene_updated", steps=steps)
    record.scene_after["digest"] = digest(scene)
    record.executed = executed
    receipt = {"status":"committed" if accepted else "rejected","transactionID":"ack-1"}
    goals = s.conversation_memory.goals
    goals.record(s, record, {"turn_kind":"scene_edit", "commitReceipts":[receipt]}, uncertain=uncertain)
    s.conversation_memory.goals = GoalMemory.model_validate_json(goals.model_dump_json())
    s.fusion_context.clear()
    s.pipeline = Obj(asset_catalog=Obj(revision="r1"))
    return s


@pytest.mark.parametrize("text,basis", [("间隔五厘米吧", "edge_to_edge"),
    ("Leave 50 millimeters between them.", "edge_to_edge"), ("中心距改为0.05米", "center_to_center")])
def test_spacing_reply_reuses_confirmed_ids_and_direction_after_restart(text, basis):
    from robot_agent_brain.web.goal_input import goal_input
    from robot_agent_brain.models.failure_context import continuation_contract, read_continuation
    s = confirmed_pair()
    def decide(text, previous):
        assert previous["relative_placement"] == "right_of"
        assert "catalog" not in str(previous) and "target" not in previous
        return read_continuation(continuation_contract(previous, text=text),
                                 {"intent":"follow_up","distance_is":basis}, text, english=False)
    req = Obj(command=text, change_kind="scene_edit")
    assert goal_input(s, req, Obj(resolve_follow_up=decide)) == text
    step, = AgentService.decomposition(None, req, s)
    assert step.kind.value == "scene_edit" and step.instruction == text
    edit = s.fusion_context["amended_turn"].scene_edit
    assert [e.scene_object_ids for e in edit.entities] == [[5], [7]]
    op, = edit.operations
    assert op.operation == "move_relative" and op.relation == "right_of"
    assert op.placement_offset.basis == basis
    assert op.placement_offset.measurement.metres == pytest.approx(.05)
    s.pipeline.asset_catalog.revision = "r2"
    with pytest.raises(ValueError, match="snapshot_changed"):
        AgentService.decomposition(None, req, s)
    s.pipeline.asset_catalog.revision = "r1"
    s.scene.scene_version += 1
    with pytest.raises(ValueError, match="snapshot_changed"):
        AgentService.decomposition(None, req, s)


def test_a_failed_or_unconfirmed_pair_cannot_authorize_spacing_changes():
    from robot_agent_brain.models.failure_context import continuation_contract
    for s in [session(), completed_edit(), confirmed_pair(accepted=False),
              confirmed_pair(uncertain=True), confirmed_pair(executed=True)]:
        g = s.conversation_memory.goals
        assert g.placement is None and "relative_placement" not in g.language_goal()
        with pytest.raises(ValueError):
            continuation_contract(g.language_goal(), text="5 mm").validate_python(
                {"intent":"follow_up","distance_is":"edge_to_edge"})
    g = confirmed_pair().conversation_memory.goals
    for text in ("a gap", "5 cm or 6 cm", "改成另一个，间隔五厘米", "Is there a gap of 2 mm?",
                 "Change the separation to 2 cm and remove one of them."):
        with pytest.raises(ValueError):
            continuation_contract(g.language_goal(), text=text).validate_python(
                {"intent":"follow_up","distance_is":"edge_to_edge"})


def test_elliptical_position_amendment_carries_confirmed_domain_before_d():
    from robot_agent_brain.web.goal_input import goal_input
    from robot_agent_brain.web.service import _RecoveryReply, AgentService
    from robot_agent_brain.contracts.decomposition import Subtask
    from robot_agent_brain.models.failure_context import FollowUp
    s = completed_edit()

    def rephrase(text, previous):
        assert previous["completed_domain"] == "scene_edit"
        return FollowUp(intent="follow_up", instruction="把长条放在罐子前方")

    req = Obj(command="还是放前面", change_kind="scene_edit")
    req.command = goal_input(s, req, Obj(resolve_follow_up=rephrase))
    assert s.fusion_context["continued_domain"] == "scene_edit"
    s.pipeline = Obj(decompose=lambda *a, **kw: Obj(steps=[Subtask(kind="robot_task", instruction=req.command)]))
    with pytest.raises(_RecoveryReply) as blocked:
        AgentService.decomposition(None, req, s)
    assert blocked.value.result["error"]["code"] == "context_action_ambiguous"
    assert blocked.value.result["executed"] is False
    s.pipeline = Obj(decompose=lambda *a, **kw: Obj(steps=[Subtask(kind="scene_edit", instruction=req.command)]))
    assert AgentService.decomposition(None, req, s)[0].kind.value == "scene_edit"


@pytest.mark.parametrize("message", ["间隔五厘米吧", "5 cm apart", "3 millimetres"])
def test_length_after_completed_edit_is_context_not_an_independent_task(message):
    s = completed_edit()
    assert needs_follow_up(s.conversation_memory.goals, message)


@pytest.mark.parametrize("message", [
    "把它们向右移动5厘米", "Move them 3 cm to the east.", "再把书往前挪8毫米",
    "Use the arm to move the block 5 cm to the right.", "在它右侧10厘米处增加一个小球",
])
def test_length_in_an_action_does_not_trigger_rewriting_a_completed_add(message):
    from robot_agent_brain.web.goal_input import goal_input
    s = session()
    g = s.conversation_memory.goals
    g.record(s, turn(command="增加两个苹果", outcome="scene_updated"),
             {"turn_kind":"scene_edit"}, uncertain=False)
    s.fusion_context.clear()
    assert not g.placement
    assert not needs_follow_up(g, message)
    assert goal_input(s, Obj(command=message), Obj()) == message


def planned():
    s = session()
    obj = s.conversation_memory.goals
    s.fusion_context["predictions"] = [
        {"request_id":"r1","planned_commands":[{"arm":"arm1","skill_name":"PickAndPlace",
            "command_id":"1","parameters":{"PickUp":{"target":5},"PlaceOn":{"target":7}}}]}]
    obj.record(s, turn(), {}, uncertain=False)
    s.fusion_context = {}
    return s


def test_proposed_landing_projects_only_the_goal_and_expires_with_it():
    from robot_agent_brain.contracts.task_intent import PlacementTarget
    from robot_agent_brain.models.failure_context import _SetSeparation
    from robot_agent_brain.session.fusion_memory import ProposedPlacement

    words = "把第一个盘子放到另一个的右边，留四厘米"
    offset = _SetSeparation(intent="follow_up", distance_is="edge_to_edge").offset(words)
    target = PlacementTarget(kind="relative_object", reference="dest", relation="right_of", offset=offset)
    op = Operation(operation_id="op-1", task_type="pick_and_place", source="item", destination="dest",
                   placement_target=target)
    assert ProposedPlacement.from_intent(Obj(operations=[op, op])) is None
    assert ProposedPlacement.from_intent(Obj(operations=[
        op.model_copy(update={"placement_target": PlacementTarget(kind="container_interior")})
    ])) is None
    s = session()
    s.fusion_context["proposed_placement"] = ProposedPlacement.from_intent(Obj(operations=[op]))
    goals = s.conversation_memory.goals
    goals.record(s, turn(command=words), {}, uncertain=False)
    restored = GoalMemory.model_validate_json(goals.model_dump_json())
    assert restored.language_goal() == {"state":"planned_only","remaining":[words],
                                        "proposed_placement":{"relation":"right_of","distance":"四厘米"}}
    s.fusion_context = {"intent":"new_task"}
    restored.record(s, turn("web-2","拿起另一个"), {}, uncertain=False)
    assert "proposed_placement" not in restored.language_goal()


def test_confirmed_receipts_and_control_runs_require_positive_writeback_evidence():
    s = session()
    g = s.conversation_memory.goals
    receipts = [{"transactionID": "a", "status": "committed"},
                {"transactionID": "b", "status": "rejected"},
                {"transactionID": "a", "status": "committed"},
                {"transactionID": "c"},
                {"transactionID": "d", "accepted": True},
                {"transactionID": "e", "status": "rejected", "accepted": True}]
    steps = [{"executed": True, "execution": {"request_id": key, "writeback_status": state}}
             for key,state in [("r1","committed"), ("r2","committed"), ("r3","discarded")]]
    steps.append({"executed":False, "outcome":"answered"})
    g.record(s, turn(outcome="failed"), {"metrics":{"steps":steps}, "commitReceipts":receipts}, uncertain=False)
    assert g.confirmed.transaction_ids == ["a", "d"]
    assert g.confirmed.control_run_ids == ["r1", "r2"]
    assert g.confirmed.control_run_id == "r2"
    assert g.lifecycle == "failed"


def test_proposal_never_changes_confirmed_physical_state_even_on_restart():
    s = planned()
    g = s.conversation_memory.goals
    assert g.confirmed.hands == {"single":None}
    assert g.confirmed.transaction_ids == []
    assert g.lifecycle == "planned"
    assert g.predictions[0]["expected_effects"][0]["destination"] == 7
    assert g.confirmed.objects[0]["position"] == [.12, .13, .18]
    assert g.confirmed.objects[0].get("support") is None
    g.record(s, turn(), {}, uncertain=False)
    assert len(g.revisions)==1
    assert GoalMemory.model_validate_json(g.model_dump_json()) == g
    snapshots = deepcopy(g.confirmed)
    s.fusion_context = {"intent":"status"}
    g.record(s, turn("web-2","Done?","answered"), {}, uncertain=False)
    assert g.confirmed == snapshots and g.lifecycle == "planned" and g.predictions
    s.fusion_context = {"intent":"cancel"}
    g.record(s, turn("web-3","Cancel","answered"), {}, uncertain=False)
    assert g.lifecycle == "cancelled" and not g.remaining and not g.predictions
    assert not needs_follow_up(g, "also the orange")


def test_confirmation_never_advances_when_state_unknown():
    s = planned()
    g = s.conversation_memory.goals
    before = deepcopy(g.confirmed)
    s.holding_object = 5
    g.record(s, turn("web-2"), {}, uncertain=True)
    assert g.lifecycle == "needs_verification" and g.confirmed == before


def test_multiple_amendments_have_per_role_provenance():
    s = session()
    g = s.conversation_memory.goals
    g.record(s, turn(outcome="clarification_required"), {}, uncertain=False)
    for seq,role,value in [(2,"source","left"),(3,"destination","left"),(4,"source","right")]:
        s.fusion_context = {"intent":"revise", "edits":[dict(subject_role=role, field="selection",value=value)]}
        g.record(s, turn(str(seq), value,"clarification_required"), {}, uncertain=False)
    assert g.goal_id == "web-1" and g.original_goal == "把杯子放进盒子"
    assert g.changes["destination.selection"]["value"]=="left"
    assert g.changes["source.selection"]["value"]=="right"
    assert g.revisions[-1].replaced == [dict(turn="2", subject_role="source", field="selection",value="left")]


def service(intent, instruction):
    def follow(text, previous):
        assert previous["state"]=="planned_only" and "planned_commands" not in str(previous)
        return FollowUp(intent=intent, instruction=instruction)
    app = Obj(provider=Obj(fusion_router=True, resolve_follow_up=follow))
    return Obj(app=app, config=Obj())


def test_ordinary_memory_does_not_preclassify_the_live_utterance(monkeypatch):
    from robot_agent_brain.web import goal_input as owner

    def forbidden(*_):
        pytest.fail("the model owns normal live continuation decisions")

    monkeypatch.setattr(owner, "explicit_new_goal", forbidden)
    request = Obj(command="拿起另一只苹果。", sessionID="s")
    s = planned()
    agent = service("new_task", "wrong rewrite")
    assert owner.goal_input(s, request, agent.app.provider) == request.command
    assert s.fusion_context["intent"] == "new_task"
    chain = Obj(state=Obj(value="waiting_user"), failed_user_turn_ids=["first"],
                step_ledger=[Obj(confirmed_effects=False)])
    waiting = Obj(conversation_memory=Obj(unresolved_chain=chain, goals=s.conversation_memory.goals),
                  fusion_context={})
    # None delegates to the existing R request, rather than asking U for
    # another interpretation or assigning a direction in Python.
    assert owner.goal_input(waiting, request, agent.app.provider) is None
    assert not waiting.fusion_context
    assert owner.supersede(waiting, request, chain) == request.command
    assert chain.state.value == "superseded" and chain.latest_question is None
    assert waiting.fusion_context == {"intent": "new_task"}


@pytest.mark.parametrize("command", [
    "现在拿起最左边的白杯子", "Open the cabinet.", "请抓起绿色的苹果",
    "桌上还有几件工具？", "还有多少绿色的球", "场景中有没有餐具？",
    "Count the green trays.", "How many cups are on the table?",
    "哪一个是浅色的？", "Which one is the largest?", "哪两个物体靠近台面中心？",
    "Which container is open?",
])
def test_new_imperative_never_appends_unsubmitted_work(command):
    s = planned()
    s.conversation_memory.goals.pending_questions = [{"utterance":"那个","question":"哪一个？"}]
    result = AgentService._maybe_recover(service("append", command), s, Obj(command=command,sessionID="s"))
    assert result == command and s.fusion_context["intent"] == "new_task"


@pytest.mark.parametrize("text", ["拿起左边的", "然后再关上抽屉", "关上它", "拿起另一个梨",
                                  "Open that one.", "Grab the blue block too.", "再拿起铅笔"])
def test_ellipsis_and_additions_cannot_count_as_standalone_actions(text):
    from robot_agent_brain.session.fusion_memory import explicit_new_goal
    assert not explicit_new_goal(text)


@pytest.mark.parametrize("text", [
    "已经放进去了几个？", "还有几步？", "你有没有抓住它？", "有没有拿到？", "剩下那些呢？",
    "再放几个。", "我想换几只", "放完以后有几支笔？", "How many steps are left?",
    "How many did you move?", "Are there any of them left?", "Count those too.",
    "你选的是哪一个？", "哪一个是你要拿的？", "Which one have you chosen?", "哪一个？", "Which one?"
])
def test_do_not_interrupt_proposal_to_answer_ambiguous_counts_or_execution_status(text):
    from robot_agent_brain.session.fusion_memory import independent_inventory_read
    assert not independent_inventory_read(text)


@pytest.mark.parametrize("command,intent,instruction,expected", [
    ("换成桌子","revise","把杯子放到桌上","把杯子放到桌上"),
    ("再关门","append","关门","把杯子放进盒子，然后关门"),
    ("把苹果改红","new_task","fake rewrite","把苹果改红"),
    ("你刚才执行完了吗","status","fake reply","尚未执行"),
    ("不用做这个了","cancel","fake reply","保留已提交的结果"),
    ("随便","ask","移动到哪里？","移动到哪里？"),
])
def test_plan_follow_up(command,intent,instruction,expected):
    s=planned()
    outcome=AgentService._maybe_recover(service(intent,instruction),s,Obj(command=command,sessionID="s"))
    if isinstance(outcome,dict):
        assert not outcome["executed"] and expected in outcome["reply"]
    else:
        assert outcome==expected
    assert s.fusion_context["intent"]==intent


def test_resume_keeps_frozen_prefix_and_locked_tail():
    rows=[StepLedgerEntry(step_id=f"step-{idx}", original_step_index=idx,
            instruction=text, status=status, route_hint=kind)
          for idx,(text,kind,status) in enumerate([
             ("增加香蕉","scene_edit","committed"),("拿起杯子","robot_task","clarification"),
             ("有几个球","scene_query","not_run")],1)]
    chain=Obj(step_ledger=rows)
    ctx={"intent":"refine","resume":True}
    clause=Subtask(kind="robot_task",instruction="拿起左边的杯子")
    restored=validate_resume([clause],chain,ctx)
    assert ctx["repaired_step"]==2
    assert [s.instruction for s in restored]==["增加香蕉","拿起左边的杯子","有几个球"]
    with pytest.raises(ValueError,match="scope"):
        validate_resume([clause,clause],chain,ctx)
    with pytest.raises(ValueError,match="route"):
        validate_resume([Subtask(kind="scene_edit",instruction="再增加香蕉")],chain,ctx)


def test_question_about_a_revision_does_not_become_the_goal_after_restart():
    s = planned()
    text = "放前面"
    answer = AgentService._maybe_recover(service("ask", "相对哪个目标？"), s, Obj(command=text,sessionID="s"))
    assert answer["outcome"] == "clarification_required"
    g = s.conversation_memory.goals
    before = deepcopy(g.predictions)
    g.record(s, turn("web-2", text, "clarification_required"), {}, uncertain=False)
    g = GoalMemory.model_validate_json(g.model_dump_json())
    assert g.lifecycle == "waiting" and needs_follow_up(g, "那个托盘")
    recent = g.language_goal()
    assert recent["remaining"] == ["把杯子放进盒子"] and recent["unresolved_revision"][0]["utterance"] == text
    assert before == g.predictions
    s.fusion_context = {"intent":"revise"}
    g.record(s, turn("web-3","把杯子放在托盘前面"),{},uncertain=False)
    assert not g.pending_questions and g.remaining == ["把杯子放在托盘前面"]


def test_merged_segment_retains_language_steps_but_does_not_authorize_extra_effects():
    source = ["拿起零件", "放到收纳箱里"]
    entry = StepLedgerEntry(step_id="step-2", original_step_index=2, instruction="；然后".join(source),
           source_clauses=source, route_hint="robot_task",status="plan_ready_unexecuted")
    committed = StepLedgerEntry(step_id="step-1",original_step_index=1,
           instruction="增加收纳箱",route_hint="scene_edit",status="committed")
    ledger = [committed, entry]
    s = session()
    g = s.conversation_memory.goals
    g.record(s,turn(steps=ledger),{},uncertain=False)
    assert g.language_goal()["remaining"] == source
    entry.status = "clarification"
    good = [Subtask(kind="robot_task",instruction=v) for v in ["拿起红色零件",source[1]]]
    chain = Obj(step_ledger=ledger)
    ctx = {}
    assert validate_resume(good,chain,ctx)[1:] == good and ctx["repaired_step"] == 2
    for bad in (good[1:], good + [good[0]], [good[0]] * 2,
                [good[0],Subtask(kind="scene_edit",instruction="删除收纳箱")]):
        with pytest.raises(ValueError,match="scope"):
            validate_resume(bad,chain,{})


def test_early_reply_proves_observed_identity_without_reusing_a_previous_commit():
    from robot_agent_brain.web.service import _read_only_identity
    from robot_agent_brain.web.protocol import digest
    scene = SceneConfig(scene_schema_version=1, scene_id=11, scene_version=4, scene_name="Desk",
                        scene_sub_version=2, objects=[])
    platform = Obj(receipts=[{"transactionID":"an-old-transaction"}])
    session = Obj(scene=scene, sync_state="synchronized", platform=platform)
    request = Obj(sceneDigest=digest(scene))
    assert _read_only_identity(session, request) == {
        "scene_id":11,"scene_version":4,"scene_sub_version":2,"sceneDigest":request.sceneDigest,
        "commitReceipts":[]}
    assert _read_only_identity(session, Obj(sceneDigest="old")) == {}
    for key, value in (("pending_execution_request","request"), ("sync_state","unknown"),
                       ("platform",Obj(lease_uncertain=True)), ("scene",None)):
        modified = Obj(**{**vars(session),key:value})
        assert _read_only_identity(modified, request) == {}


def test_rejected_protocol_step_can_resume_with_no_selection_or_replay():
    from robot_agent_brain.session.fusion_memory import project_recovery, retry_rejected_step, Confirmed
    from robot_agent_brain.session.conversation_memory import FailureChain
    memory = ConversationMemory()
    memory.goals.confirmed = Confirmed(source_turn="web-5", scene_id=5, version=1, sub_version=0,
        focus=[31], hands={"single": None}, transaction_ids=["tx-5"], completed_steps=["first"], digest="current")
    first = StepLedgerEntry(step_id="first", original_step_index=1, instruction="增加一个盒子",
                            route_hint="scene_edit", status="committed")
    attempt = {"executed": False, "outcome": "failed", "error": {"stage": "semantic_validation"}}
    item = StepLedgerEntry(step_id="second", original_step_index=2, instruction="把它向前挪2厘米",
        route_hint="scene_edit", status="rejected", attempts=[attempt],
        scene_before={"scene_digest": "current"}, scene_after={"scene_digest": "current"})
    third = StepLedgerEntry(step_id="third", original_step_index=3, instruction="看看剩下几个",
                            route_hint="scene_query", status="not_run")
    chain = FailureChain(chain_id="fc-5",root_failure_turn_id="web-5",
        root_instruction="增加一个盒子，把它向前挪2厘米，看看剩下几个",step_ledger=[first,item,third])
    assert not project_recovery(memory, chain)["unresolved_slots"]
    for text in ("继续刚才没完成的步骤。", "Please retry the failed step!", "接着做"):
        decision = retry_rejected_step(chain,memory,text,"current")
        assert decision.resolved_instruction == item.instruction
        assert decision.target_step_id == "second" and not decision.amendments
    for text in ("继续改成别的颜色", "Retry with the other box", "右边那个", "后面的都不做了"):
        assert retry_rejected_step(chain,memory,text,"current") is None
    assert retry_rejected_step(chain,memory,"继续","changed") is None
    for patch in (dict(status="clarification"),dict(control_run_ids=["req"]),dict(attempts=[]),
                  dict(receipts=[{}]),dict(scene_after=None),dict(status="committed"),
                  dict(confirmed_effects=["holding"]),dict(attempts=[dict(attempt,executed=True)]),
                  dict(attempts=[dict(attempt,error={"stage":"control"})])):
        variant = chain.model_copy(update={"step_ledger":[first,item.model_copy(update=patch),third]})
        assert retry_rejected_step(variant,memory,"继续","current") is None
    item.status = "clarification"
    assert project_recovery(memory, chain)["unresolved_slots"] == ["selection_or_action"]


def test_project_recovery_uses_original_task_once_even_when_root_turn_was_evicted():
    from robot_agent_brain.session.fusion_memory import project_recovery
    from robot_agent_brain.session.conversation_memory import FailureChain
    chain = FailureChain(chain_id="fc-1",root_failure_turn_id="web-old",
                         root_instruction="把所有相同类别的物品收好")
    data = project_recovery(ConversationMemory(), chain)
    assert [row.turn_id for row in data["history"]] == ["web-old"]
    assert data["current_scene_context"] == {} and data["history"][0].outcome == "archived"


def test_second_answer_keeps_the_first_amendment_across_restart():
    from robot_agent_brain.session.fusion_memory import retain_revision, project_recovery
    from robot_agent_brain.session.conversation_memory import FailureChain
    old = "Put a part in a bin"
    modified = "Put the left part in a bin"
    chain = FailureChain(chain_id="fc",root_failure_turn_id="web-1",root_instruction=old,
        step_ledger=[StepLedgerEntry(step_id="step-1",original_step_index=1,
                                   instruction=old,status="clarification")])
    retain_revision(chain, turn("web-2",modified,"clarification_required",evidence=Obj()))
    memory = ConversationMemory(active_failure_chain=chain)
    after = ConversationMemory.model_validate_json(memory.model_dump_json())
    projection = project_recovery(after,after.active_failure_chain)
    assert projection["latest_task_draft"]["current_goal"] == modified
    assert projection["step_ledger"][0]["instruction"] == modified
    assert after.active_failure_chain.root_instruction == old
    chain.step_ledger[0].status="committed"
    retain_revision(chain, turn("web-3","rewritten","clarification_required",evidence=Obj()))
    assert chain.step_ledger[0].instruction == modified


def test_append_delta_is_not_duplicated_when_the_model_echoes_the_prefix():
    from robot_agent_brain.session.fusion_memory import append_proposal
    first = "把文具都收回盒子"
    assert append_proposal([first],first+"后，关上盒子") == first+"后，关上盒子"
    assert append_proposal([first],first+"，然后清点") == first+"，然后清点"
    assert append_proposal([first],first) == first+"，然后"+first
    assert append_proposal([first],"收另一个盒子") == first+"，然后收另一个盒子"


def test_merged_operations_do_not_repeat_connectives_or_change_original_clauses():
    from robot_agent_brain.contracts.decomposition import Subtask
    from robot_agent_brain.models.task_decomposition import execution_segments
    from robot_agent_brain.session.fusion_memory import append_proposal

    for original, merged in [
        (["甲放入乙。", "然后把丙放回去"], "甲放入乙；然后把丙放回去"),
        (["Pick it up.", "Then put it down."], "Pick it up; Then put it down."),
        (["Pick A", "Place A", "Pick A"], "Pick A; then Place A; then Pick A"),
        (["倾倒0.5升", "再倒0.5升"], "倾倒0.5升；再倒0.5升"),
    ]:
        steps = [Subtask(kind="robot_task", instruction=s) for s in original]
        groups, sources = execution_segments(steps)
        assert [g.instruction for g in groups] == [merged]
        assert sources == [original] and [s.instruction for s in steps] == original
    assert append_proposal(["甲放入乙。"], "然后搬丙。") == "甲放入乙，然后搬丙。"
    assert append_proposal(["Pick A."], "Pick A then place A.", english=True) == "Pick A then place A."


@pytest.mark.parametrize("pending,words,revision",[
    (["把球放在盆子右边，留七厘米"], "后面比较好", "把球放在盆子后面，留七厘米"),
    (["把除中间以外的两个零件都放进纸箱"], "剩下那两个先放右边的",
        "把除中间以外的两个零件都放进纸箱，其中先放右边的"),
    (["把左边的球放到盆子右边"], "改放到右边的抽屉", "把左边的球放到右边的抽屉"),
    (["把球放到盆子右边","拿起尺子"], "前面", None),
    (["把杯子放到桌上"], "左边的", None),
    (["把杯子放到桌上"], "前面那个", None),
    (["把杯子放到桌上"], "左边那个盒子", None),
    (["把杯子放到桌上"], "不要左边", None),
])
def test_pending_modifier_goes_to_one_language_owner(pending, words, revision):
    s=planned()
    s.conversation_memory.goals.remaining = list(pending)
    received=[]
    def revise(text, previous):
        received.append((text,previous))
        return FollowUp(intent="revise" if revision else "ask", instruction=revision or "Which role?")
    app=service("revise","unused")
    app.app.provider.resolve_follow_up = revise
    outcome=AgentService._maybe_recover(app,s,Obj(command=words,sessionID="s"))
    assert received == [(words, {"state":"planned_only", "remaining":pending})]
    assert s.conversation_memory.goals.remaining == pending
    if revision:
        assert outcome == revision
    else:
        assert not outcome["executed"] and outcome["reply"] == "Which role?"


@pytest.mark.parametrize("command,expected",[
    ("那就把这件衣服拿起来",True),("我是说，把盒子放在台子上",True),
    ("把它放进去",False),("把右边那个拿起来",False),("把罐子放回去",False),
    ("把上一个放到那边",False),("不对，改成蓝色的",False),("放到旁边",False)
])
def test_new_command_after_an_unsatisfied_turn(command,expected):
    from robot_agent_brain.session.fusion_memory import named_transitive_command
    assert named_transitive_command(command) == expected


def test_proposal_undo_after_answer_retains_only_unexecuted_goals():
    s = session()
    goal = s.conversation_memory.goals
    s.fusion_context = {"intent": "new_task"}
    goal.record(s, turn("web-1", "先新增托盘，再拿一个零件", "clarification_required"),{},uncertain=False)
    s.fusion_context = {"intent": "refine", "direct_answer": True, "amended_turn": True,
                        "amendment_scope": {"subject_role": "source"}}
    answer = turn("web-2", "左边的")
    answer.effective_instruction = "拿一个零件"
    goal.record(s,answer,{},uncertain=False)
    s.fusion_context = {"intent": "revise"}
    goal.record(s,turn("web-3", "拿右边的零件"),{},uncertain=False)
    saved = GoalMemory.model_validate_json(goal.model_dump_json())
    assert saved.language_goal()["prior_wording"] == [{"remaining":["拿一个零件"],
                                                       "answers":{"source":"左边的"}}]
    assert "新增" not in str(saved.language_goal())
    saved.record(s,turn("web-4", "拿另一个", "scene_updated"),{},uncertain=False)
    assert not saved.prior_wording


def test_follow_up_decision_cannot_inject_or_replay_committed_actions():
    from robot_agent_brain.models.failure_context import continuation_contract, read_continuation
    waiting = continuation_contract({"state": "planned_only"})
    done = continuation_contract({"state": "completed"})
    selected = continuation_contract({"state":"planned_only", "answers":{"source":"left"}})
    previous = continuation_contract({"state":"planned_only"}, restorable=True)
    assert read_continuation(previous, {"intent":"restore"}, "undo", english=True,
                             previous_clauses=["put A", "put B"]).instruction == "put A, then put B"
    permutation = {"intent":"reorder", "original_actions":["pick A", "put B"], "new_order":[2,1]}
    assert read_continuation(waiting,permutation,"reverse",english=True).instruction.startswith("put B")
    assert read_continuation(waiting,{"intent":"new_task"},"X",english=True).instruction == "X"
    for adapter, data in [(waiting,dict(permutation,new_order=[2,2])),
                          (done,{"intent":"restore"}), (waiting,{"intent":"restore"}),
                          (selected,{"intent":"restore"}),
                          (previous,{"intent":"restore","instruction":"made up"}),
                          (done,permutation), (selected,{"intent":"append","instruction":"new"}),
                          (waiting,{"intent":"new_task","instruction":"something else"}),
                          (done,{"intent":"revise","instruction":"old"})]:
        with pytest.raises(ValueError):
            read_continuation(adapter,data,"change it",english=True)


@pytest.mark.parametrize("text,expected",[
    ("改拿最靠外的蓝色夹子","拿起最靠外的蓝色夹子"),
    ("改成抓取红色卷尺","拿起红色卷尺"),
    ("这次只拿起绿色积木。","拿起绿色积木"),
    ("换成抓右侧那个",None),
    ("改拿前面的",None),
    ("改拿蓝色瓶子再放在布上",None),
    ("只拿两只",None),
    ("先拿右边的刷子",None),
    ("拿起右边的刷子，换到盒子里",None),
])
def test_action_revision_has_no_implicit_carry_destination(text,expected):
    test_pending_modifier_goes_to_one_language_owner(["把杯子放进盒子"], text, expected)
    test_pending_modifier_goes_to_one_language_owner(["把杯子放进盒子","关上门"], text, None)


@pytest.mark.parametrize("message,verb", [
    ("将外侧的工具改成白色。", "改"),
    ("把托盘往后挪两厘米。", "挪"),
    ("Rotate the green bottle by 30 degrees.", "rotate"),
    ("Delete the spare bolts.", "delete"),
])
def test_edit_instead_of_proposal_accepts_only_quote_and_uses_original_message(message, verb):
    from robot_agent_brain.models.failure_context import continuation_contract, read_continuation
    adapter = continuation_contract({"state": "planned_only"})
    body = dict(intent="revise", verb=verb, action="current_only")
    current = read_continuation(adapter, body, message, english=False)
    assert (current.intent, current.instruction) == ("new_task", message)
    with pytest.raises(ValueError):
        read_continuation(adapter, dict(body, instruction="old"), message, english=False)
    with pytest.raises(ValueError):
        read_continuation(adapter, dict(body, verb="fake"), message, english=False)



def test_a_selector_change_can_keep_the_source_action():
    from robot_agent_brain.models.failure_context import continuation_contract, read_continuation
    adapter = continuation_contract({"state": "planned_only"})
    revised = "Put the red block in the basket."
    choice = dict(intent="revise", verb="change", action="transfer", instruction=revised)
    change = read_continuation(adapter, choice, "Change it to the red one.", english=True)
    assert (change.intent, change.instruction) == ("revise", revised)


@pytest.mark.parametrize("message,verb,revised", [
    ("这次改抓右边那支笔。", "抓", "拿起最右边的笔"),
    ("Just pick up the nearest tool instead.", "pick up", "Pick up the nearest tool."),
])
def test_amendment_takes_the_end_condition_from_the_model(message, verb, revised):
    from robot_agent_brain.models.failure_context import continuation_contract, read_continuation
    session = planned()
    session.conversation_memory.goals.remaining = ["Move the tool to the rack"]
    app = service("revise", "unused")
    response = dict(intent="revise", verb=verb, action="grasp_only",
                    source=revised.removeprefix("拿起").removeprefix("Pick up "))
    def interpret(text, previous):
        return read_continuation(continuation_contract(previous), response,
                                 text, english=message.isascii())
    app.app.provider.resolve_follow_up = interpret
    assert AgentService._maybe_recover(app, session, Obj(command=message, sessionID="s")) == revised
    assert session.fusion_context["revision_action"] == "grasp_only"
    assert session.fusion_context["edits"][0]["evidence"]["text"] == verb
    with pytest.raises(ValueError):
        interpret(message, {"state": "completed"})
    response["instruction"] = "Move the spanner to the rack."
    with pytest.raises(ValueError):
        interpret(message, {"state": "planned_only"})
    del response["instruction"]
    response["verb"] = "an action that the user never requested"
    assert interpret(message, {"state":"planned_only"}).intent == "ask"


def test_unexecuted_destination_cannot_be_restored_into_a_grasp_only_amendment():
    from robot_agent_brain.models.failure_context import hold_only_turn
    turn = Obj(instruction="任意用户措辞", task_intent=Obj(operations=[Obj(task_type="grasp")]))
    assert hold_only_turn(turn) is turn
    turn.task_intent.operations.append(Obj(task_type="pick_and_place"))
    blocked = hold_only_turn(turn)
    assert blocked.status == "clarification_required" and not blocked.task_intent
    assert blocked.instruction == turn.instruction


def test_active_action_can_survive_a_colour_revision_but_undo_history_cannot_authorize_it():
    from robot_agent_brain.models.failure_context import continuation_contract, read_continuation
    adapter = continuation_contract({"state":"planned_only"}, restorable=True)
    response = dict(intent="revise", verb="pick up", action="grasp_only",
                    source="the green one")
    pending = ["Pick up one of the tools"]
    changed = read_continuation(adapter, response, "The green one", english=True,
                                active_clauses=pending)
    assert changed.action == "grasp_only" and changed.intent == "revise"
    blocked = read_continuation(adapter, response, "The green one", english=True,
                                active_clauses=["Which tool is red?"], previous_clauses=pending)
    assert blocked.intent == "ask"


def test_only_confirmed_hands_resolve_the_held_role():
    s=planned()
    intent=TaskIntent(instruction="把手里的东西放到盒子里",entities=[
        TaskEntity(entity_id="item",semantic_name="held_item",category="object"),
        TaskEntity(entity_id="dest",semantic_name="box",category="object")],
        operations=[Operation(operation_id="op-1", task_type="pick_and_place",
                               source="item",destination="dest",
                               placement_target={"kind":"container_interior","reference":"dest"})])
    def bind(held,arms=None):
        return bind_confirmed_hands(intent,s.scene,arm_states=arms,held=held,by_arm={},aliases={},assets=None)
    with pytest.raises(ValueError,match="grounding_missing"):
        bind(None)
    with pytest.raises(ValueError,match="state_unknown"):
        bind(5,Obj(arms={"single":Obj(holding_object=None,state_known=False)}))
    with pytest.raises(ValueError,match="state_unknown"):
        bind(25)
    with pytest.raises(ValueError,match="grounding_ambiguous"):
        bind(None, Obj(arms={"left":Obj(holding_object=5,state_known=True),
                             "right":Obj(holding_object=7,state_known=True)}))
    assert bind(5).entities[0].scene_object_ids==[5] and not intent.entities[0].scene_object_ids
    s.holding_object=5
    s.fusion_context={"intent":"cancel"}
    s.conversation_memory.goals.record(s, turn("web-2","取消","answered"),{},uncertain=False)
    assert s.conversation_memory.goals.confirmed.hands=={"single":5}
