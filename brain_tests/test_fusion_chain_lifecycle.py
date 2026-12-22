"""A closed goal cannot swallow a later confirmation request."""
from types import SimpleNamespace as State

import pytest

from robot_agent_brain.session.conversation_memory import (
    ConversationMemory, FailureChain, FailureChainState, StepLedgerEntry)
from robot_agent_brain.web.service import AgentService


def isolated_service(tmp_path):
    session = State(scene=None, sync_state="synchronized", conversation_memory=ConversationMemory(),
                    pending_execution_request=None, pending_step_ledger=[], last_recovery_evidence=None)
    app = State(provider=State(fusion_router=True), get_session=lambda _:session,
                _save_session=lambda _:None, store=State(directory=lambda _:tmp_path))
    return State(app=app, progress={}, config=State(conversation_recovery_max_failed_user_turns=5)), session


def dialogue(agent, session, instruction, index, reply=None):
    req=State(sessionID="A",clientRequestID=str(index), command=instruction)
    session.fusion_context={"predictions":[]}
    answer=AgentService._maybe_recover(agent, session, req)
    if reply is not None:
        assert answer==instruction
        answer=reply
    assert isinstance(answer,dict)
    meta=AgentService._record_conversation_turn(agent,req,index,answer,None,False)
    assert meta,agent.progress
    session.conversation_memory=ConversationMemory.model_validate_json(session.conversation_memory.model_dump_json())
    return meta


@pytest.mark.parametrize("prior",["cancel", "discard"])
def test_next_ambiguity_starts_fresh_after_cancellation_or_failed_simulation(tmp_path,prior):
    agent,s=isolated_service(tmp_path)
    clarify={"outcome":"clarification_required","error":{"code":"grounding_ambiguous"},
             "clarification_question":"哪一个？"}
    first=dialogue(agent,s,"移动一个物体",1,clarify)
    assert first["continuation_available"]
    if prior=="cancel":
        result=dialogue(agent,s,"不用了",2)
    else:
        result=AgentService._record_conversation_turn(agent,State(sessionID="A",command="放下",clientRequestID="2"),
                         2,dict(outcome="failed",execution={"simulation_discarded":True}),None,False)
    assert result["chain_state"]=="cancelled"
    assert s.conversation_memory.unresolved_chain is None
    second=dialogue(agent,s,"把工具放进收纳箱",3,clarify)
    assert second["continuation_available"] and second["failed_user_turns"]==1
    assert second["root_failure_turn_id"]=="web-3"
    assert second["goal_id"]!=first["goal_id"]
    chain=s.conversation_memory.unresolved_chain
    assert chain.root_instruction=="把工具放进收纳箱" and chain.latest_question=="哪一个？"
    assert chain.step_ledger[0].instruction==chain.root_instruction


@pytest.mark.parametrize("status,code",[
    ("blocked_reconciliation","conversation_recovery_blocked"),
    ("exhausted","conversation_recovery_exhausted")])
def test_unresolved_states_still_guard_against_replay(tmp_path,status,code):
    agent, s = isolated_service(tmp_path)
    s.conversation_memory.active_failure_chain=FailureChain(chain_id="old",root_failure_turn_id="before",
                     root_instruction="move the cups", state=FailureChainState(status))
    s.fusion_context={}
    req=State(sessionID="A",command="右边的")
    assert AgentService._maybe_recover(agent,s,req)["error"]["code"]==code


def test_ledger_is_the_source_of_truth_even_when_rendered_steps_are_incomplete():
    checkpoint=StepLedgerEntry(step_id="s-3",original_step_index=3,instruction="搬运",
                   status="rejected",confirmed_effects=["7"],receipts=[{"receipt":3}])
    chain=FailureChain(chain_id="A",root_failure_turn_id="1",root_instruction="long")
    chain.capture_steps(State(step_ledger=[checkpoint]),{"metrics":{"steps":[{"step":"shortened"}]}},context={})
    checkpoint.confirmed_effects.clear()
    assert chain.step_ledger[0].confirmed_effects==["7"]
    assert chain.step_ledger[0].receipts==[{"receipt":3}]
