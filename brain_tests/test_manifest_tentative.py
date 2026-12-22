"""Partial answers cannot act as authority until the actual open role is supplied."""

from dataclasses import replace

import pytest
from test_context_v3_safety_audit import session
from test_manifest_diff import scene

from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.context_v3.manifest.state import ManifestState, Unresolved
from robot_agent_brain.context_v3.manifest.tentative import remember
from robot_agent_brain.context_v3.manifest.view import build


def partial():
    s = session()
    view = scene("第一个放到右侧，第二个换个方向")
    plan = decode(
        dict(
            intent="clarify",
            question="第二个放哪个方向？",
            missing={"id": "p2", "role": "destination"},
            steps=[
                dict(
                    id="p1",
                    edit={"destination": {"relation": "right_of"}},
                    quote="第一个放到右侧",
                )
            ],
        ),
        view,
    )
    waiting = Run(view, decision=plan)
    waiting.unresolved = Unresolved(
        turn=view.turn,
        text=view.current,
        reason="context_needs_clarification",
        question=plan.question,
        candidate=plan.model_dump(),
    )
    remember(s, waiting)
    assert not waiting.program and not waiting.activated
    state = view.state.model_copy(deep=True)
    state.unresolved = waiting.unresolved
    s.conversation_memory.manifest = ManifestState.model_validate_json(
        state.model_dump_json()
    )
    s.conversation_memory.pending_context = list(view.pending)
    assert s.conversation_memory.pending_context[0].origin.revision == 1
    return s, build(s, "owner", "第二个改到左侧", "answer")


def both(v, slot="p2"):
    return Run(
        v,
        decision=decode(
            dict(
                intent="update",
                steps=[
                    dict(
                        id=k,
                        quote=v.current,
                        edit={"destination": {"relation": "left_of"}},
                    )
                    if k == slot
                    else dict(id=k)
                    for k in ("p1", "p2")
                ],
            ),
            v,
        ),
    )


def test_supplement_has_two_utterances_one_revision_after_restart():
    s, v = partial()
    assert v.memory["pending_question"]["missing"] == dict(id="p2", role="destination")
    assert v.memory["tentative"] == [
        dict(id="p1", edit={"destination": {"relation": "right_of"}})
    ]
    r = both(v)
    compile_run(s, r, None)
    x, y = r.program.actions
    field = "destination.relation"
    assert (
        x.origin.fields[field].value == "right_of"
        and x.origin.fields[field].turn == "2"
    )
    assert (
        y.origin.fields[field].value == "left_of"
        and y.origin.fields[field].turn == "answer"
    )
    assert x.origin.revision == y.origin.revision == 2
    assert r.program.revision.changed == {"abc": [field], "def": [field]}
    assert len(r.segments) == 1 and not r.activated
    assert not any(p.origin.fields for p in s.conversation_memory.pending_context)


def test_cannot_apply_staged_answer_to_different_slot_or_scene():
    s, v = partial()
    with pytest.raises(ValueError, match="context_goal_ambiguous"):
        compile_run(s, both(v, slot="p1"), None)
    s.scene.scene_version += 1
    with pytest.raises(ValueError, match="context_reference_stale"):
        compile_run(s, both(v), None)


def test_new_task_does_not_consume_unconfirmed_patch():
    s, v = partial()
    v = replace(v, current="桌面有什么物体")
    r = Run(
        v,
        decision=decode(
            {"intent": "new_task", "steps": [{"id": "n1", "quote": v.current}]}, v
        ),
    )
    from types import SimpleNamespace

    compile_run(s, r, SimpleNamespace(decide_routes=lambda clauses: ["scene_query"]))
    assert r.program.revision.changed == {}
    assert r.program.revision.superseded == ["abc", "def"]
    assert not r.program.actions[0].origin.fields
