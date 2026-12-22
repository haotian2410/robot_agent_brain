"""Retain separate scopes for a question and a correction to a different role."""

import pytest
from test_context_v3_safety_audit import session
from test_manifest_diff import old

from robot_agent_brain.context_v3.contracts import RoleSet
from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.context_v3.manifest.state import ManifestState
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.context_v3.projection import present
from robot_agent_brain.contracts.turn import BrainTurn


def waiting():
    s = session()
    p = old("pending", "apple", "basket", 1)
    p.bindings = {}
    p.unresolved = "destination"
    p.origin.groups["source"] = RoleSet(
        mode="one", requested_count=1, candidate_ids=[11, 12]
    )
    p.grants["source"] = present(s, "A", [11, 12])
    f = BrainTurn.model_validate(p.canonical)
    intent = f.task_intent.model_dump(mode="json")
    intent["entities"].append(
        {"entity_id": "table", "semantic_name": "table", "category": "surface"}
    )
    intent["spatial_relations"] = [
        dict(subject="x", relation="on", reference="table", scope="selection"),
        dict(subject="x", relation="leftmost", scope="selection"),
    ]
    p.canonical["task_intent"] = intent
    p.conditions["source.selection"] = "leftmost"
    s.conversation_memory.pending_context = [p]
    s.conversation_memory.manifest = ManifestState(
        owner="A", goal_id="g", revision=1, state="waiting_user"
    )
    return s, p


def test_only_a_single_candidate_grant_and_no_history_permission():
    s, p = waiting()
    v = build(s, "A", "把它们删了", "t2")
    assert len(v.pointers) == 1 and v.candidates == frozenset(v.pointers)
    assert next(iter(v.memory["references"].values()))["scope"] == "candidates"
    assert v.memory["pending"][0]["select"] == "destination"
    p.roles["source"] = present(s, "A", [12])
    p.origin.groups["source"].selected_ids = [12]
    v = build(s, "A", "下一步", "t3")
    assert not v.candidates and [q.ids for q in v.pointers.values()] == [(12,)]


@pytest.mark.parametrize(
    "text", ["不对，我选桌面上右边的", "Actually the right one on the table."]
)
def test_revise_previous_comparison_without_replacing_outstanding_role(text):
    s, p = waiting()
    v = build(s, "A", text, "t2")
    decision = decode(
        dict(
            intent="update",
            steps=[
                dict(
                    id="p1",
                    quote=v.current,
                    edit={"source": {"selection": "rightmost"}},
                )
            ],
        ),
        v,
    )
    r = Run(v, decision=decision)
    compile_run(s, r, None)
    (q,) = r.program.actions
    f = BrainTurn.model_validate(q.canonical)
    assert [(z.relation, z.reference) for z in f.task_intent.spatial_relations] == [
        ("on", "table"),
        ("rightmost", None),
    ]
    assert q.grants["source"].ids == (11, 12)
    assert q.unresolved == "destination"
    assert s.conversation_memory.pending_context[0].conditions == {
        "source.selection": "leftmost"
    }
