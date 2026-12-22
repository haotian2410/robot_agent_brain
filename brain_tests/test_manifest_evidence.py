"""Completed steps remain auditable, and their semantic projection stays narrow."""

from types import SimpleNamespace as NS

from test_context_v3_safety_audit import session

from robot_agent_brain.context_v3.contracts import StepRecord, TurnFact
from robot_agent_brain.context_v3.manifest.effects import _committed_edits
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.context_v3.projection import present
from robot_agent_brain.session.conversation_memory import ConversationTurn


def install(s, *facts):
    s.conversation_memory.upsert_turn(
        ConversationTurn(
            turn_id="t1",
            session_id="A",
            sequence=1,
            raw_user_text="previous conversation should not be serialized",
            final_outcome="scene_updated",
            context_facts=list(facts),
        )
    )


def edit(s, kind, ids, *, deleted=(), params=(), confirmed=True):
    return TurnFact(
        instruction="private transcript",
        outcome="scene_updated" if confirmed else "failed",
        operations=[kind],
        roles={"focus": present(s, "A", ids)} if ids else {},
        record=StepRecord(
            step_uid=kind,
            goal_id="protected_id",
            revision=1,
            step_revision=1,
            segment_id="s",
            confirmed=confirmed,
            edits=list(params),
            removed_ids=list(deleted),
        ),
    )


def test_recent_committed_parameters_exclude_transport_and_failed_edits():
    s = session()
    unit = NS(
        scene_edit=NS(
            operations=[
                NS(
                    operation="update_properties",
                    properties={"color": "blue", "secret": "evidence"},
                ),
                NS(operation="rotate", axis="y", angle_deg=-30, properties={}),
            ]
        )
    )
    params = _committed_edits(unit)
    assert params == [
        {"index": 0, "color": "blue"},
        {"index": 1, "axis": "y", "degrees": -30},
    ]
    install(
        s,
        edit(s, "update_properties", [11], params=params),
        edit(s, "rotate", [12], params=[{"color": "red"}], confirmed=False),
    )
    v = build(s, "A", "同样的颜色", "t2")
    assert v.memory["recent"][-1]["steps"][0]["committed_parameters"] == params
    assert len(v.pointers) == 1
    for raw in (
        "private transcript",
        "secret",
        "protected_id",
        "previous conversation",
        "red",
    ):
        assert raw not in v.memory_json


def test_recreated_id_does_not_reinstate_a_retired_set():
    s = session()
    install(
        s,
        edit(s, "old", [11, 12]),
        edit(s, "remove", [], deleted=[11]),
        edit(s, "add", [11]),
    )
    v = build(s, "A", "最后新增的那个", "t2")
    old, _, added = v.memory["recent"][-1]["steps"]
    assert not old["roles"] and old["unavailable"] == ["focus"]
    assert v.pointers[added["roles"]["focus"]].ids == (11,)
    assert len(v.pointers) == 1


def test_failed_removal_does_not_revoke_any_member():
    s = session()
    install(
        s,
        edit(s, "old", [11, 12]),
        edit(s, "remove", [], deleted=[11], confirmed=False),
    )
    v = build(s, "A", "上一组", "t2")
    assert v.pointers["r1"].ids == (11, 12)
