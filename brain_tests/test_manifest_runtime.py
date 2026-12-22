"""Exercise both U paths without exposing a task UID or a scene to robot U."""

import json
from types import SimpleNamespace as Obj

import pytest
from test_context_v3_safety_audit import session
from test_fusion_router import provider
from test_manifest_diff import old, scene
from test_recolored_selection import item, scene_

from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.domain import _lineage
from robot_agent_brain.context_v3.manifest.edits import amend_step
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.context_v3.manifest_safety import (
    check_operation,
    check_reuse,
)
from robot_agent_brain.context_v3.projection import present
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.models.fusion_roles import VERSION
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest


def robot_response():
    return {
        "v": VERSION,
        "s": "accepted",
        "k": "robot_task",
        "e": [
            {"id": key, "n": name, "c": cat, "al": [word], "ct": 1}
            for key, name, cat, word in (
                ("a", "apple", "object", "苹果"),
                ("b", "basket", "container", "篮子"),
                ("c", "banana", "object", "香蕉"),
                ("d", "tray", "container", "托盘"),
                ("e", "orange", "object", "橙子"),
            )
        ],
        "o": [
            {
                "si": step,
                "op": "pick_and_place",
                "sr": src,
                "ds": dest,
                "pt": {"ki": "container_interior", "rl": "inside"},
                "dp": [],
            }
            for step, src, dest in (
                ("u1", "a", "b"),
                ("u1", "c", "b"),
                ("u2", "e", "d"),
            )
        ],
    }


def request(scene=None):
    steps = {"u1": "把苹果和香蕉放进篮子", "u2": "再把橙子放进托盘"}
    return TaskUnderstandingRequest(
        instruction="，".join(steps.values()),
        route_hint="robot_task",
        step_units=steps,
        preserve_omissions=True,
        step_references={},
        scene_context=scene or {},
        task_memory=["NOT_FOR_U"],
    )


def test_actual_request_boundary_keeps_labels_but_not_history():
    model, requests = provider(robot_response(), robot_response())
    # An empty reference grant is distinct from the legacy None.
    for content in ({"objects": [{"note": "NOT_FOR_U"}]}, {"robot": "DIFFERENT"}):
        turn = model.understand_turn(request(content))
        assert turn.operation_steps == {"op-1": "u1", "op-2": "u1", "op-3": "u2"}
    assert requests[0] == requests[1]
    payload = json.loads(requests[0]["messages"][-1]["content"])
    assert payload["step_units"] == request().step_units
    assert "NOT_FOR_U" not in json.dumps(requests[0])


def test_correlated_multi_op_lineage_and_narrow_withdrawal():
    model, _ = provider(robot_response())
    q = request()
    v = scene(q.instruction, rows=[])
    run = Run(
        v,
        decision=decode(
            dict(
                intent="new_task",
                steps=[
                    dict(id="n1", quote=q.step_units["u1"]),
                    dict(id="n2", quote=q.step_units["u2"]),
                ],
            ),
            v,
        ),
    )
    sess = session(
        scene_(
            item(7, 0),
            item(8, 0.2, name="banana", ref="banana"),
            item(12, 0.35, name="basket", ref="basket", category="container"),
        )
    )
    compile_run(sess, run, Obj(decide_routes=lambda items: ["robot_task"] * len(items)))
    (seg,) = run.segments
    assert seg.begin(sess) is None
    turn = model.understand_turn(q)
    before = turn.model_copy(deep=True)
    seg.check_turn(turn)
    one, two = seg.parts
    assert seg.lineage == {"op-1": one.key, "op-2": one.key, "op-3": two.key}
    prev = BrainTurn.model_validate(one.canonical)
    one.roles = {
        "source": present(sess, "owner", [7, 8]),
        "destination": present(sess, "owner", [12]),
    }
    one.bindings = {"a": [7], "c": [8], "b": [12]}
    one.origin.changes = {"source": {"exclude": "banana"}}
    change = one.origin.changes.copy()
    revised = amend_step(sess, one, v.state)
    check_operation(
        quote="Don't move the banana",
        instruction=one.instruction,
        turn=revised,
        previous=prev,
        changes=change,
    )
    assert one.grants["source"].ids == (7,)
    assert one.bindings == {"a": [7], "b": [12]}
    assert [op.source for op in revised.task_intent.operations] == ["a"]
    assert [e.entity_id for e in revised.task_intent.entities] == ["a", "b"]
    assert one.origin.groups["source"].excluded_ids == [8]
    assert turn == before
    assert [op.source for op in seg.units[two.key].task_intent.operations] == ["e"]
    turn.operation_steps["op-2"] = "u2"
    turn.operation_steps["op-3"] = "u1"
    with pytest.raises(ValueError, match="operation_order_invalid"):
        _lineage(seg, turn)
    del turn.operation_steps["op-3"]
    with pytest.raises(ValueError, match="origin_missing"):
        _lineage(seg, turn)


@pytest.mark.parametrize("text", ["把玻璃壶拿起来", "Pick up the jug", "grab the bowl"])
def test_lone_pickup_cannot_authorize_an_unmentioned_delivery(text):
    turn = BrainTurn.model_validate(old("p", "jug", "tray", 7).canonical)
    with pytest.raises(ValueError, match="motion_not_authorized"):
        check_operation(quote=text, instruction=turn.instruction, turn=turn)


@pytest.mark.parametrize(
    "text",
    [
        "请交换这两件事的次序",
        "调转一下先后顺序",
        "Reverse the order. Keep both placements the same.",
    ],
)
def test_reorder_can_only_change_order(text):
    check_reuse(
        quote=text,
        previous="Put the ball on the box; put the mouse near the book",
        permutation=True,
    )
