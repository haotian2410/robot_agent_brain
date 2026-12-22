"""Structure repair cannot manufacture a new grant or alter an existing one."""

from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace as Obj

import pytest
from test_manifest_diff import scene

from robot_agent_brain.context_v3 import manifest_safety
from robot_agent_brain.context_v3.manifest.diff import compile_plan, decode
from robot_agent_brain.context_v3.manifest.entry import compile_run
from robot_agent_brain.context_v3.manifest.protocol import wire
from robot_agent_brain.context_v3.manifest.reader import _parse, _prompt
from robot_agent_brain.context_v3.manifest.runtime import Run
from robot_agent_brain.contracts.turn import BrainTurn


def test_system_describes_only_available_context():
    v = scene("任意输入")
    blank = replace(v, by_alias={}, pointers={}, fresh=True)
    active = _prompt(v)
    assert "follow_up" in active and "update" in active
    assert "update" not in _prompt(blank) and "follow_up" not in _prompt(blank)
    assert "update" not in _prompt(replace(v, blocked="conflict"))
    assert "p3" not in _prompt(replace(v, by_alias={"p1": v.pending[0]}))


def test_unchanged_output_gets_one_structural_diagnostic_never_reorders_in_python():
    v = scene("Reverse the order.")
    obj = dict(intent="update", quote=v.current, steps=[dict(id="p1"), dict(id="p2")])
    with pytest.raises(ValueError, match="context_update_no_change"):
        _parse(v, obj, wire(v), None, 0, 0)
    assert [row["id"] for row in obj["steps"]] == ["p1", "p2"]
    obj["steps"].reverse()
    plan, *_ = _parse(v, obj, wire(v), None, 0, 0)
    assert [i.key for i in compile_plan(v, plan).actions] == ["def", "abc"]


def test_new_action_on_same_id_cannot_replay_a_grab_by_repeating_reference():
    v = scene("把第二个落点改成蓝色")
    v.by_alias["p2"].roles["destination"] = v.pointers["r2"]
    obj = dict(
        intent="update",
        steps=[
            dict(id="p1"),
            dict(id="p2", quote=v.current, edit={"destination": {"ref": "r2"}}),
        ],
    )
    with pytest.raises(ValueError, match="context_edit_no_delta"):
        _parse(v, obj, wire(v), None, 0, 0)
    v.by_alias["p2"].unresolved = "destination"
    plan, *_ = _parse(v, obj, wire(v), None, 0, 0)
    assert plan.steps[1].edit == {"destination": {"ref": "r2"}}


def test_authority_issue_once_but_applied_only_to_this_grantee_and_revision(
    monkeypatch,
):
    row = scene("x").pending[0]
    v = scene(row.instruction, rows=[])
    plan = dict(intent="new_task", steps=[dict(id="n1", quote=v.current)])
    run = Run(v, decision=decode(plan, v))
    calls = []
    orig = manifest_safety.check_step

    def count(**kwargs):
        calls.append(kwargs["instruction"])
        return orig(**kwargs)

    monkeypatch.setattr(manifest_safety, "check_step", count)
    compile_run(Obj(), run, Obj(decide_routes=lambda items: ["robot_task"]))
    part = run.program.actions[0]
    turn = BrainTurn.model_validate(row.canonical)
    run.audit(part, turn)
    run.audit(part, turn)
    assert calls == [part.instruction]
    receipt = run.permissions[part.key]
    with pytest.raises(FrozenInstanceError):
        receipt.owner = "different"
    with pytest.raises(ValueError, match="context_action_conflict"):
        receipt.verify("B", part, turn, None)
    for prop in ("key", "instruction", "route", "revision"):
        other = part.model_copy(deep=True)
        if prop == "revision":
            other.origin.revision += 1
        else:
            setattr(other, prop, "b")
        with pytest.raises(ValueError, match="context_action_conflict"):
            run.audit(other, turn) if prop != "key" else receipt.verify(
                run.owner, other, turn, None
            )
    assert calls == [part.instruction]
