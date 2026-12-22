"""Fail closed when one capability would silently change a different step."""

from dataclasses import replace

import pytest
from test_context_v3_revise import change, pending_steps
from test_context_v3_safety_audit import compile_checked, pending_grasp, session

from robot_agent_brain.context_v3.authority import verify_operand_evidence
from robot_agent_brain.context_v3.contracts import Pending, Pointer, Step
from robot_agent_brain.context_v3.projection import build
from robot_agent_brain.session.conversation_memory import ConversationTurn


@pytest.mark.parametrize("intent", ["append", "continue", "revise"])
@pytest.mark.parametrize("suffix", ["scene_edit", "scene_layout", "robot_task"])
def test_query_does_not_authorize_an_unrelated_unfinished_tail(intent, suffix):
    s = pending_steps("删除方块", "处理球")
    s.conversation_memory.pending_context[0].route = "scene_edit"
    s.conversation_memory.pending_context[1].route = suffix
    text = "How many objects are here?"
    step = {"source_text": text}
    with pytest.raises(ValueError, match="context_action_ambiguous"):
        compile_checked(s, text, {"intent": intent, "steps": [step]}, "scene_query")
    assert len(s.conversation_memory.pending_context) == 2
    run = compile_checked(s, text, {"intent": "new_task", "steps": [step]}, "scene_query")
    assert [p.step.kind for p in run.segments] == ["scene_query"]


def test_deictic_identity_fence_does_not_depend_on_grant_for_the_other_role():
    s = session()
    for text, instruction, kind in [
        ("把它放进杯子", "把香蕉放进杯子", "banana"),
        ("把香蕉放回刚才的杯子里", "把香蕉放进杯子里", "mug"),
        ("Put the same banana inside the mug", "Put a banana in the cup", "banana"),
        ("把香蕉放回它里面", "把香蕉放进杯子里", "mug"),
    ]:
        prior = Pointer((100,), (kind,), 1, "A")
        snap = replace(build(s, "A", text), expired={"previous.source": prior})
        step = Step(step=1, source_text=text, instruction=instruction)
        with pytest.raises(ValueError, match="context_reference_stale"):
            verify_operand_evidence(s, snap, step)
        verify_operand_evidence(s, replace(snap, expired={}), step)


def test_an_authorized_previous_container_cannot_replace_a_new_explicit_destination():
    s = session()
    source = "改放到杯子里"
    snap = build(s, "A", source)
    with pytest.raises(ValueError, match="context_operand_evidence_lost"):
        verify_operand_evidence(s, snap, Step(step=1, source_text=source, instruction="把香蕉放进篮子里"))
    verify_operand_evidence(s, snap, Step(step=1, source_text=source, instruction="put the banana in a mug"))


@pytest.mark.parametrize("text", ["另一件", "the remaining piece", "另一个", "左边那个"])
def test_singular_alternative_does_not_authorize_whole_collection(text):
    s = session()
    pending_grasp(s)
    with pytest.raises(ValueError, match="context_schema_invalid"):
        compile_checked(s, text, change(text, "target.selection", "all"))


@pytest.mark.parametrize("text,limit", [("两个都要", 2), ("both", 2), ("全部", None)])
def test_amended_quantifier_does_not_broaden_explicit_cardinality(text, limit):
    s = session()
    pending_grasp(s)
    run = compile_checked(s, text, change(text, "target.selection", "all"))
    entity = run.segments[0].parts[0].canonical["task_intent"]["entities"][0]
    assert entity["count"] == (limit or 1)
    assert entity["all_available"] is (not limit)


def test_revision_cannot_drop_the_explicit_action_to_replay_a_previous_goal():
    s = pending_steps("把纸盒放入箱子")
    s.conversation_memory.recent_turns.append(
        ConversationTurn(
            turn_id="t1",
            session_id="A",
            sequence=1,
            raw_user_text="把纸盒放入箱子",
            final_outcome="plan_ready",
        )
    )
    text = "本轮任务改拿左边的纸盒"
    with pytest.raises(ValueError, match="context_motion_evidence_lost"):
        compile_checked(
            s,
            text,
            {"intent": "revise", "steps": [{"source_text": text, "instruction": "把左边的纸盒放入箱子"}]},
            "robot_task",
        )
    run = compile_checked(
        s,
        text,
        {"intent": "new_task", "steps": [{"source_text": text, "instruction": "拿左边的纸盒"}]},
        "robot_task",
    )
    assert [seg.step.instruction for seg in run.segments] == ["拿左边的纸盒"]


def test_noop_permutation_is_not_a_revision():
    s = pending_steps("拿起苹果", "关门")
    text = "不要第一件事"
    with pytest.raises(ValueError, match="context_step_order_unchanged|context_action_ambiguous"):
        compile_checked(s, text, change(text, "step_order", [1, 2]))


@pytest.mark.parametrize("tail", ["最后关好柜门", "最后把柜门关好", "最后关上柜门"])
def test_retraction_of_terminal_step_preserves_earlier_goals(tail):
    s = pending_steps("把茶杯移入柜中", tail)
    text = "不用关了"
    run = compile_checked(s, text, change(text, "withdraw_last", "close"))
    assert [p.instruction for p in run.steps] == ["把茶杯移入柜中"]
    assert run.segments[0].parts[0].prohibitions == ["close"]


def test_single_unbound_language_reference_supplies_no_instance_id():
    s = session()
    s.conversation_memory.pending_context = [Pending(key="a", instruction="Pick a card", route="robot_task")]
    t = "Put it in the box instead"
    run = compile_checked(
        s,
        t,
        {"intent": "revise", "steps": [{"source_text": t, "instruction": "Put the card in the box instead"}]},
        "robot_task",
    )
    assert not run.segments[0].parts[0].bindings
    assert not run.segments[0].parts[0].grants


def test_language_only_append_remains_subject_to_joint_grounding_in_one_segment():
    s = pending_steps("Put a cloth inside the cupboard")
    text = "Close it afterwards"
    decision = {
        "intent": "append",
        "steps": [{"source_text": text, "instruction": "Close the cupboard afterwards"}],
    }
    run = compile_checked(s, text, decision, "robot_task")
    assert len(run.segments) == 1
    assert len(run.segments[0].parts) == 2
    assert not any(p.grants or p.bindings for p in run.segments[0].parts)
    # A different task type is an execution boundary, not a single grounding.
    with pytest.raises(ValueError):
        compile_checked(pending_steps("Put a cloth inside the cupboard"), text, decision, "scene_edit")


@pytest.mark.parametrize("utterance", ["好的", "等一下", "继续", "取消", "okay", "wait", "go on"])
@pytest.mark.parametrize("task,route", [("删除桌上的方块", "scene_edit"), ("把球排成直线", "scene_layout")])
def test_a_bare_acknowledgement_cannot_invent_a_write(utterance, task, route):
    s = session()
    s.conversation_memory.recent_turns.append(
        ConversationTurn(
            turn_id="t1", session_id="A", sequence=1, raw_user_text="撤销计划", final_outcome="answered"
        )
    )
    row = {"source_text": utterance, "instruction": task}
    with pytest.raises(ValueError, match="context_write_not_authorized|context_action_ambiguous"):
        compile_checked(s, utterance, {"intent": "follow_up", "steps": [row]}, route)
