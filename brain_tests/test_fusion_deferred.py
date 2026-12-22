"""A reply can add work while the original role is unresolved. No command is issued yet."""
from types import SimpleNamespace as NS
import pytest
from jsonschema import Draft202012Validator
from robot_agent_brain.models.failure_context import (
    FailureContextRequest, PendingAddition, expand_revision, failure_context_wire_schema,
)
from robot_agent_brain.session.conversation_memory import ConversationMemory, FailureChain
from robot_agent_brain.web.service import AgentService


def test_only_waiting_fusion_grants_quoted_addition():
    text = "Keep the earlier goal, then move both tools and retain their colors."
    req = FailureContextRequest(root_failure_turn_id="t", current_user_text=text,
                                allowed_recovery_actions=["ask_user","append_task"])
    schemas = [failure_context_wire_schema(fusion=fusion,current_text=text,allow_append=append)
               for fusion, append in ((False,True),(True,False),(True,True))]
    obj = {"decision":"append_task","instruction":text.split(", ")[1]}
    assert [Draft202012Validator(s).is_valid(obj) for s in schemas] == [False, False, True]
    assert isinstance(expand_revision(obj, req), PendingAddition)
    for invalid in (dict(instruction="move both tools"),dict(instruction="Move none."),
                    dict(source_turn_id="t2"),dict(amendments=[])):
        with pytest.raises(ValueError, match="wire_invalid"):
            expand_revision({**obj,**invalid}, req)
    with pytest.raises(ValueError, match="not_authorized"):
        expand_revision(obj, req.model_copy(update={"allowed_recovery_actions":["ask_user"]}),schema=schemas[-1])


def test_cannot_omit_negation_or_an_interior_subtask():
    text = "另外不要移动其他物体"
    req = FailureContextRequest(root_failure_turn_id="t", current_user_text=text, allowed_recovery_actions=["append_task"])
    with pytest.raises(ValueError,match="wire_invalid"):
        expand_revision({"decision":"append_task","instruction":"移动其他物体"},req)


def pending():
    chain = FailureChain(chain_id="chain", root_failure_turn_id="web-1",
        root_instruction="把零件放进收纳箱", latest_question="哪个零件？", failed_user_turn_ids=["web-1"])
    memory = ConversationMemory(active_failure_chain=chain)
    memory.goals.current_goal = chain.root_instruction
    memory.goals.remaining = [chain.root_instruction]
    return NS(scene=None, sync_state="synchronized", pending_execution_request=None,
              pending_step_ledger=[], last_recovery_evidence=None,
              conversation_memory=memory, fusion_context={})


def resolve(session, text, decision):
    calls = []
    def accept(r):
        calls.append(r)
        return expand_revision(decision, r)
    agent = NS(app=NS(provider=NS(fusion_router=True,recover_failure=accept,calls=[])),
               config=NS(conversation_recovery_max_input_chars=20000), progress={})
    response = AgentService._maybe_recover(agent, session, NS(command=text,sessionID="s",clientRequestID="c2"))
    assert len(calls) == 1
    return response


@pytest.mark.parametrize("full,addition",[
    ("保留刚才的步骤，接下来将小球移到右边", "接下来将小球移到右边"),
    ("Then count the plates too.","Then count the plates too."),
])
def test_only_the_additional_utterance_waits_with_the_confirmed_goal(full,addition):
    session = pending()
    before = session.conversation_memory.active_failure_chain.model_dump()
    reply = resolve(session, full, {"decision":"append_task","instruction":addition})
    assert not reply["executed"] and reply["clarification_question"]=="哪个零件？"
    assert session.fusion_context["intent"]=="append" and session.fusion_context["queued"]
    state=ConversationMemory.model_validate_json(session.conversation_memory.model_dump_json())
    assert state.goals.queued_goals==[addition]
    assert state.active_failure_chain.model_dump()==before
    assert state.goals.remaining==[state.active_failure_chain.root_instruction]


def test_prefix_alone_cannot_enqueue_a_reference():
    s=pending()
    result=resolve(s, "另外那个呢？", {"decision":"ask_user","question":"是右边的那个吗？"})
    assert result["clarification_question"]=="是右边的那个吗？"
    assert not s.conversation_memory.goals.queued_goals


def test_injected_pending_turn_cannot_drop_a_quoted_negation():
    from robot_agent_brain.models.failure_context import PendingAddition
    from robot_agent_brain.semantics.recovery_guard import validate_recovery_scope
    invalid = PendingAddition(decision="append_task", source_turn_id="a", instruction="抓住它")
    with pytest.raises(ValueError, match="append_not_authorized"):
        validate_recovery_scope(invalid, root_instruction="把工具改为蓝色", current_user_text="暂时不要抓住它")
