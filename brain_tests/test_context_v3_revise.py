"""Unexecuted agendas: identity, scope and vetoes survive revision."""

import pytest
from test_context_v3_safety_audit import compile_checked, entity_, grasp, session

from robot_agent_brain.context_v3.contracts import Pending
from robot_agent_brain.context_v3.projection import build
from robot_agent_brain.context_v3.reader import decode_page
from robot_agent_brain.context_v3.schema import wire
from robot_agent_brain.contracts.task_intent import Operation
from robot_agent_brain.web.protocol import digest


def pending_steps(*texts):
    s = session()
    s.conversation_memory.pending_context = [
        Pending(key=f"p{i + 1}", instruction=t, route="robot_task") for i, t in enumerate(texts)
    ]
    return s


def change(text, name, value):
    return {"intent": "revise", "change": {"field": name, "value": value, "quote": text}}


def test_revise_one_unbound_region_keeps_the_unstarted_query():
    s = pending_steps("拿起盒子", "放下盒子", "查询杯子")
    s.conversation_memory.pending_context[-1].route = "scene_query"
    text = "只要拿起来"
    steps = [{"source_text": text, "instruction": "拿起盒子"}]
    rev = {"intent": "revise", "steps": steps}
    with pytest.raises(ValueError, match="context_schema_invalid"):
        compile_checked(s, text, rev, "robot_task")
    whole = compile_checked(s, text, dict(rev, replace_scope="segment"), "robot_task")
    assert [r.instruction for r in whole.steps] == ["拿起盒子", "查询杯子"]
    assert [r.origin for r in whole.steps] == ["current", "pending"]
    first = compile_checked(s, text, dict(rev, replace_scope="first"), "robot_task")
    assert [r.instruction for r in first.steps] == ["拿起盒子", "放下盒子", "查询杯子"]


def test_step_permutation_is_lossless_or_rejected():
    s = pending_steps("把球放在盘子上", "把钥匙放进盒子")
    t = "两件事还是放在原本说的位置，调换顺序"
    rev = compile_checked(s, t, change(t, "step_order", [2, 1]))
    assert [v.instruction for v in rev.steps] == ["把钥匙放进盒子", "把球放在盘子上"]
    for order in ([1, 1], [0, 1], [1], [2, 1, 3]):
        with pytest.raises(ValueError):
            compile_checked(s, t, change(t, "step_order", order))
    s.conversation_memory.pending_context[-1].depends_on["target"] = "p1"
    with pytest.raises(ValueError):
        compile_checked(s, t, change(t, "step_order", [2, 1]))


@pytest.mark.parametrize("question", ["先做第一件还是第二件？", "打开门，还是关上门", "two or one?"])
def test_question_cannot_authorize_a_permutation(question):
    s = pending_steps("打开门", "关上门")
    with pytest.raises(ValueError):
        compile_checked(s, question, change(question, "step_order", [2, 1]))


def test_still_as_sentence_initial_is_not_a_choice():
    s = pending_steps("把盒子放到盘子后面")
    t = "还是放前面"
    rev = compile_checked(
        s,
        t,
        {"intent": "revise", "steps": [{"source_text": t, "instruction": "把盒子放到盘子前面"}]},
        "robot_task",
    )
    assert rev.steps[0].instruction == "把盒子放到盘子前面"


def test_negation_cannot_be_reintroduced_by_u_after_withdrawal():
    s = pending_steps("放入物体", "关门")
    t = "最后不要关了"
    rev = compile_checked(s, t, change(t, "withdraw_last", "close"))
    assert len(rev.steps) == 1 and rev.steps[0].instruction == "放入物体"
    bad = grasp()
    bad.task_intent.operations[0].task_type = type(bad.task_intent.operations[0].task_type)("close")
    with pytest.raises(ValueError, match="context_negation_dropped"):
        rev.segments[0].check_turn(bad)
    assert rev.segments[0].turn is None
    assert len(build(s, "A", t).pending) == 2
    unrelated = pending_steps("拿起新书", "放到架子上")
    assert "withdraw_last" not in build(unrelated, "A", t).patches


@pytest.mark.parametrize(
    "text",
    [
        "不用关，取出书",
        "别关，算了",
        "No need to close it, open it.",
        "不要关，打开别的盒子",
    ],
)
def test_withdrawing_one_step_never_swallows_a_new_action_or_cancel(text):
    s = pending_steps("放入物体", "关门")
    assert "withdraw_last" not in build(s, "A", text).patches


@pytest.mark.parametrize(
    "tail,text",
    [
        ("把容器关上", "不用关闭，保持打开"),
        ("Close the box", "Don't close it, leave it open"),
        ("打开容器", "不要打开，保持关闭"),
    ],
)
def test_veto_matches_single_predicate_only(tail, text):
    s = pending_steps("放下工具", tail)
    assert "withdraw_last" in build(s, "A", text).patches
    s = pending_steps("放下工具", tail + "，再拿一个东西")
    assert "withdraw_last" not in build(s, "A", text).patches


@pytest.mark.parametrize(
    "old,ok",
    [
        ("Pick up that mug.", True),
        ("Where is that mug?", False),
        ("Do not pick up the mug.", False),
        ("Move the mug five centimeters.", False),
    ],
)
def test_deferred_action_needs_original_authorization(old, ok):
    s = pending_steps(old)
    s.conversation_memory.pending_context[0].route = None
    s.conversation_memory.goals.pending_questions = [{"question": "Which one?"}]
    t = "The leftmost one."
    result = {"intent": "continue", "steps": [{"source_text": t, "instruction": "Pick up the leftmost mug."}]}
    if ok:
        assert compile_checked(s, t, result, "robot_task").segments
    else:
        with pytest.raises(ValueError, match="context_motion_not_authorized"):
            compile_checked(s, t, result, "robot_task")


def test_rephrasing_unfinished_goal_keeps_veto_but_new_task_is_independent():
    s = pending_steps("拿起物体")
    s.conversation_memory.pending_context[0].prohibitions = ["close"]
    t = "拿起球"
    for intent, vetoes in (("revise", ["close"]), ("new_task", [])):
        run = compile_checked(s, t, {"intent": intent, "steps": [{"source_text": t}]}, "robot_task")
        assert run.segments[0].parts[0].prohibitions == vetoes


def test_project_semantic_slots_without_grounding_identifiers():
    import json

    s = session()
    turn = grasp()
    item = turn.task_intent.entities[0]
    item.color = "blue"
    item.scene_object_ids = [123456]
    p = Pending(
        key="p1",
        instruction=turn.instruction,
        route="robot_task",
        canonical=turn.model_dump(mode="json"),
        unresolved="target",
    )
    s.conversation_memory.pending_context = [p]
    s.conversation_memory.goals.pending_questions = [{"question": "candidate #123456?"}]
    memory = build(s, "A", "the other one").memory
    assert memory["pending_roles"] == {"target": {"name": "apple", "color": "blue"}}
    assert memory["pending_question"] == {"select": "target"}
    assert "123456" not in json.dumps(memory)


def test_projection_keeps_alias_only_roles_distinct_and_explicit_action_requires_step():
    from test_context_v3_safety_audit import pending_grasp

    from robot_agent_brain.context_v3.amendments import role_summary

    s = session()
    pending_grasp(s)
    p = s.conversation_memory.pending_context[0]
    target = p.canonical["task_intent"]["entities"][0]
    target["semantic_name"], target["aliases"] = "", ["can", "jar"]
    assert role_summary(p)["target"] == {"names": ["can", "jar"]}
    assert "target.selection" in build(s, "A", "左边那个").patches
    for text in ("把左边的罐子放进盒子", "Pick up the can on the left"):
        assert "target.selection" not in build(s, "A", text).patches


def test_only_the_matching_unexecuted_terminal_may_be_removed():
    s = session()
    turn = grasp()
    turn.task_intent.entities.append(entity_("drawer", "container"))
    turn.task_intent.operations.append(
        Operation(operation_id="op-2", task_type="close", target="drawer", depends_on=["op-1"])
    )
    s.conversation_memory.pending_context = [
        Pending(
            key="p1",
            instruction=turn.instruction,
            route="robot_task",
            canonical=turn.model_dump(mode="json"),
            catalog_revision=s.pipeline.asset_catalog.revision,
            scene_digest=digest(s.scene),
            clauses=["拿起苹果", "关上抽屉"],
        )
    ]
    for t in ("不用打开", "不要关还是打开？", "不用抓苹果", "别放物品"):
        assert "withdraw_last" not in build(s, "A", t).patches
    t = "不要关了"
    rev = compile_checked(s, t, change(t, "withdraw_last", "close"))
    assert len(rev.segments) == 1 and rev.segments[0].clauses == ["拿起苹果"]
    assert [x.task_type.value for x in rev.start(s, 1).task_intent.operations] == ["grasp"]


def test_pronoun_cannot_be_turned_into_independent_goal_by_changing_an_action():
    from test_context_v3_contracts import snapshot

    snap = snapshot("把它放到旁边")
    with pytest.raises(ValueError, match="context_reference_required"):
        decode_page(snap, {"intent": "new_task", "steps": [{"source_text": snap.current}]}, wire(snap))
