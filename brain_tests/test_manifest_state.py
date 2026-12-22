"""State transitions are independent of C+D, planner availability and slot ordering."""

import pytest

from robot_agent_brain.context_v3.contracts import (
    Pending,
    StepOrigin,
    StepRecord,
    TurnFact,
)
from robot_agent_brain.context_v3.manifest.state import (
    ManifestState,
    Revision,
    read_ledger,
)
from robot_agent_brain.session.conversation_memory import ConversationMemory


def test_legacy_and_stable_keys_roundtrip():
    mem = ConversationMemory.model_validate_json(
        '{"pending_context":[{"key":"p1","instruction":"task","route":"robot_task","clauses":["a","b"]}]}'
    )
    before = mem.model_dump_json()
    assert '"manifest"' not in before and '"origin"' not in before
    state, p = read_ledger(mem, "a")
    assert state.blocked == "context_legacy_proposal_unverified"
    assert p[0].key == state.legacy_map["p1"] != "p1"
    assert before == mem.model_dump_json()
    assert (state, p) == read_ledger(mem, "a")
    assert p[0].key != read_ledger(mem, "b")[1][0].key
    mem.manifest = state
    mem.pending_context = p
    recovered = ConversationMemory.model_validate_json(mem.model_dump_json())
    assert read_ledger(recovered, "a") == (state, p)
    with pytest.raises(ValueError, match="session_mismatch"):
        read_ledger(recovered, "b")


def test_journal_distinguishes_proposal_from_confirmation():
    state = ManifestState(owner="owner")
    steps = [
        Pending(
            key=k,
            instruction=k,
            origin=StepOrigin(goal_id="g", turn="1", quote=k, span=(0, 1)),
        )
        for k in "abc"
    ]
    steps[2].depends_on["target"] = "a"

    def rev(n, order, **kwargs):
        return Revision(
            goal_id="g", revision=n, turn=str(n), intent="update", order=order, **kwargs
        )

    def outcome(key, proposed):
        return TurnFact(
            instruction=key,
            outcome="plan_ready" if proposed else "scene_updated",
            record=StepRecord(
                step_uid=key,
                step_revision=1,
                goal_id="g",
                revision=1,
                segment_id="seg",
                proposed=proposed,
                confirmed=not proposed,
            ),
        )

    state.record(rev(1, list("abc")), [], steps, [outcome(k, True) for k in "abc"])
    assert state.state == "planned_only" and not state.retired
    with pytest.raises(ValueError, match="dependency_invalid"):
        state.check("owner", steps[::-1])
    kept = steps[2].model_copy(deep=True)
    kept.depends_on.clear()
    state.record(
        rev(2, ["a", "c"], withdrawn={"b": "remove second"}),
        steps,
        [kept],
        [outcome("a", False)],
    )
    assert state.retired == {"a", "b"}
    with pytest.raises(ValueError, match="completed_replay"):
        state.check("owner", [steps[0]])
    with pytest.raises(ValueError, match="duplicate_revision"):
        state.record(rev(2, ["c"]), [], [kept], [])
    state.blocked = "unverified"
    state.cancel("3", "cancel", [kept])
    assert state.state == "blocked" and state.retired == set("abc")
