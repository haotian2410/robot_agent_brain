"""60 multi-turn checks across the old five-turn boundary, including migration."""

from types import SimpleNamespace as Obj

import pytest
from test_context_v3_safety_audit import pending_grasp, session

from robot_agent_brain.context_v3.contracts import StepOrigin
from robot_agent_brain.context_v3.manifest import entry
from robot_agent_brain.context_v3.manifest.effects import finalize
from robot_agent_brain.context_v3.manifest.protocol import wire
from robot_agent_brain.context_v3.manifest.state import ManifestState
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.reliability import Attempt, ReliabilityConfig, supervising
from robot_agent_brain.session.conversation_memory import (
    ConversationMemory,
    ConversationTurn,
    FailureChainState,
    StepLedgerEntry,
)
from robot_agent_brain.web.protocol import digest


def turn(index, text):
    return ConversationTurn(
        turn_id=f"turn-{index}",
        sequence=index,
        session_id="A",
        raw_user_text=text,
        final_outcome="clarification_required",
    )


@pytest.mark.parametrize("length", [5, 6, 8, 12, 24])
@pytest.mark.parametrize("scenario", ["revise", "legacy", "unknown", "partial", "cancel", "progress"])
@pytest.mark.parametrize("en", [False, True], ids=["zh", "en"])
def test_manifest_history_survives_window(tmp_path, length, scenario, en):
    s = session()
    pending_grasp(s)
    m = s.conversation_memory
    row = m.pending_context[0]
    if en:
        row.instruction = "Pick up the apple"
    row.origin = StepOrigin(
        goal_id="g", turn="initial", quote=row.instruction, span=(0, len(row.instruction))
    )
    m.manifest = ManifestState(owner="A", goal_id="g", revision=1, state="waiting_user")
    question = "Which one?" if en else "请问是哪一个？"
    text = "The one on the left" if en else "左边那个"
    for i in range(1, length + 1):
        chain = m.begin_failure(
            turn(i, text if i > 1 else row.instruction),
            question=question,
            continuous=scenario != "legacy" or i > 5,
        )
        if scenario == "legacy" and i == 5:
            assert chain.state == FailureChainState.EXHAUSTED
            if length > 5:
                # Migration by the service happens only after the checked view is available.
                assert not build(s, "A", text, str(i + 1)).blocked
                chain.state = FailureChainState.WAITING_USER
        elif scenario != "legacy":
            assert chain.state == FailureChainState.WAITING_USER
        if i in (4, 5, length):
            path = tmp_path / "memory.json"
            path.write_text(m.model_dump_json(), encoding="utf-8")
            s.conversation_memory = m = ConversationMemory.model_validate_json(path.read_bytes())
    chain = m.active_failure_chain
    assert chain.failed_user_turn_count == length
    assert chain.root_instruction == row.instruction
    assert len(chain.failed_user_turn_ids) == len(m.recent_turns) == 5
    assert chain.archived_failure_count == length - 5
    if scenario == "unknown":
        chain.state = FailureChainState.BLOCKED_RECONCILIATION
    if scenario == "partial":
        chain.step_ledger = [
            StepLedgerEntry(
                step_id="s2",
                original_step_index=2,
                instruction=row.instruction,
                status="unknown",
                confirmed_effects=["command-1"],
            )
        ]
    snapshot = build(s, "A", text, str(length + 1))
    assert snapshot.pending[0].instruction == row.instruction
    assert snapshot.pending[0].canonical == row.canonical
    options = [item["properties"]["intent"]["enum"][0] for item in wire(snapshot)["anyOf"]]
    if scenario in {"partial", "unknown"}:
        assert snapshot.blocked and "update" not in options
    else:
        assert not snapshot.blocked and "update" in options
    if scenario not in {"cancel", "progress"}:
        return
    command = ("Cancel" if en else "取消") if scenario == "cancel" else ("Status" if en else "任务进度")
    request = Obj(
        sessionID="A",
        command=command,
        language="en-US" if en else "zh-CN",
        clientRequestID="final",
        sceneDigest=digest(s.scene),
    )
    service = Obj(
        app=Obj(provider=None),
        config=Obj(conversation_recovery_enabled=True, conversation_recovery_max_failed_user_turns=5),
    )
    before = m.manifest.model_dump()
    with supervising(Attempt(ReliabilityConfig(), 99, "local", lambda *a, **k: None)):
        reply = entry.prepare(service, s, request)
    assert reply["outcome"] == "answered" and reply["executed"] is False
    finalize(s.fusion_context["cd"], s, reply, False)
    if scenario == "cancel":
        assert m.manifest.state == "cancelled" and not m.pending_context and not m.unresolved_chain
    else:
        assert m.manifest.model_dump() == before and len(m.pending_context) == 1
        assert ("incomplete" if en else "尚未完成") in reply["reply"]
