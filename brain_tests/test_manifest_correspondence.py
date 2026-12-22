"""Exercise V3.1 boundaries through one mock U request, one simulated planning receipt and a unique edit pointer.
No real simulation, controller or planner. IDs chosen to disagree with numeric order.
"""

from types import SimpleNamespace as NS

import pytest
from test_manifest_runtime import (
    item,
    provider,
    request,
    robot_response,
    scene_,
    session,
)

from robot_agent_brain.context_v3.manifest.diff import decode
from robot_agent_brain.context_v3.manifest.effects import capture, finish
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.web.protocol import digest


@pytest.mark.parametrize("mode", ["receipt", "proposal"])
@pytest.mark.parametrize("source", ["n1.source", "n1.focus"])
def test_first_semantic_group_remains_addressable_after_merging(mode, source):
    q = request()
    obj = {
        "a": (19, "apple"),
        "c": (4, "banana"),
        "b": (11, "basket"),
        "e": (2, "orange"),
        "d": (17, "tray"),
    }
    s = session(
        scene_(
            *[
                item(
                    k,
                    n * 0.1,
                    name=kind,
                    ref=kind,
                    category="container" if tag in ("b", "d") else "object",
                )
                for n, (tag, (k, kind)) in enumerate(obj.items())
            ]
        )
    )
    s.fusion_context = {}
    instr = "把第一步的物体改成紫色"
    text = q.instruction + "，" + instr
    v = build(s, "local", text, "t")
    values = [
        dict(id="n" + str(n), quote=msg)
        for n, msg in enumerate(q.step_units.values(), 1)
    ]
    values.append(dict(id="n3", quote=instr, refs={"target": source}))
    run = Run(v, decision=decode(dict(intent="new_task", steps=values), v))
    calls = []

    def route(x):
        calls.append(x)
        return ["robot_task", "robot_task", "scene_edit"]

    compile_run(s, run, NS(decide_routes=route))
    assert len(calls) == 1 and len(run.segments) == 2
    run.verify(s, s.scene)
    run.activate(s)
    run.start(s, 1)
    m, requests = provider(robot_response())
    u = m.understand_turn(q)
    assert len(requests) == 1
    seg = run.current
    seg.check_turn(u)
    original = digest(s.scene)
    cmdmap = {17: "op-1", 66: "op-1", 45: "op-2", 4: "op-3", 6: "op-3"}
    progs = list(dict.fromkeys(cmdmap.values()))
    cap = NS(
        status="accepted",
        grounded_task=NS(
            entities=[
                NS(entity_id=key, scene_object_ids=[value[0]])
                for key, value in obj.items()
            ],
            operations=[NS(operation_id=p) for p in progs],
        ),
        planner_trace={
            "skill_plan_validation": {
                "command_operation_map": [
                    dict(command_id=j, operation_id=k) for j, k in cmdmap.items()
                ]
            }
        },
        commands=NS(request_id="req-1", commands=[NS(command_id=j) for j in cmdmap]),
        expansion_origins={},
    )
    capture(run, s, cap)
    res = {"outcome": "plan_ready", "executed": False}
    receipts = []
    if mode == "receipt":
        res.update(
            outcome="scene_updated",
            executed=True,
            scene_commit_status="committed",
            execution=dict(
                request_id="req-1",
                effect="completed",
                operation_results=[
                    dict(
                        operation_id=k,
                        command_ids=[j for j in cmdmap if cmdmap[j] == k],
                        completed_command_ids=[j for j in cmdmap if cmdmap[j] == k],
                    )
                    for k in progs
                ],
            ),
        )
        receipts.append({"status": "committed", "transaction_id": "mock-confirmed"})
    finish(run, s, res, request_id="req-1", receipts=receipts)
    one, two = seg.parts
    assert run.outcomes[one.key]["source"].ids == (19, 4)
    assert run.outcomes[two.key]["source"].ids == (2,)
    a, b = run.facts
    assert a.record.command_ids == ["17", "66", "45"] and b.record.command_ids == [
        "4",
        "6",
    ]
    assert a.record.confirmed == b.record.confirmed == (mode == "receipt")
    run.start(s, 2)
    assert digest(s.scene) == original
    assert s.fusion_context["resolved_roles"]["target"].ids == (19, 4)
