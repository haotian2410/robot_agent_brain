"""Results must retain independent plan, memory, sync and simulation denominators."""
import json
import runpy
from pathlib import Path

import pytest


def test_role_audit_joins_each_step_tightly_and_keeps_declared_numbers(tmp_path):
    tool = Path(__file__).resolve().parents[1] / "scripts/fusion/compare_roles.py"
    inspect = runpy.run_path(str(tool))["steps"]

    def write(path, content):
        path = tmp_path / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content))

    write("audit/example_evidence.json", [dict(task=18, session="A", suite="example")])
    for i in (1, 2, 3):
        layout = dict(status="accepted", turn_kind="scene_layout",
                      arrangement_spec=dict(operation="create", items=dict(requested_count=4)))
        call = dict(stage="task_understanding", status="succeeded", request_id=f"q{i}")
        write(f"diagnostics/task_understanding/call{i}.json",
              dict(task_id=18, turn=f"step{i}", expanded=layout, call=call))
        folder = f"runtime/tasks/A/step{i}/debug/"
        if i == 2:
            layout["arrangement_spec"]["items"]["requested_count"] = 3
        if i == 3:
            call["request_id"] = "stale"
        write(folder + "brain_turn.json", layout)
        write(folder + "model_calls.json", [call])
    results = inspect(tmp_path, ["example"])
    assert results["checked"]["layout.items.requested_count"] == 2
    assert results["differences"] == {"layout.items.requested_count": 1}
    assert results["review"][0]["request"] == "step2"
    assert results["skipped"]["unmatched_request"] == 1


def test_rates_reject_stale_evidence_and_keep_control_failure_separate(tmp_path):
    root = Path(__file__).resolve().parents[1]
    aggregate = runpy.run_path(str(root / "scripts/fusion/scoreboard.py"))["aggregate"]

    def write(name, rows):
        (tmp_path / f"a_{name}.json").write_text(json.dumps(rows))

    def row(i):
        return dict(suite="a", row="case", turn=i, task=10+i, session="abc", status="failed",
                    control=[], sync={"ok":True}, folder=str(i), code=None)

    items = [row(i) for i in range(1, 5)]
    items[0]["control"] = [dict(request="arm1", matched=True, sim_success=False,
                                 reported_error="PLANNING_TIMEOUT")]
    items[1]["control"] = [dict(request="arm2", matched=False, sim_success=True,
                                 reported_error=None)]
    items[2]["sync"]["ok"] = False
    items[3].update(task=None, status=None, sync=None)
    write("evidence",items)
    write("checks",[dict(task=n,ok=True) for n in (11,12,13)])
    write("memory", [dict(task=12,session="abc",passing=["turn"],issues=[]),
                     dict(task=13,session="abc",passing=["turn"],issues=["digest"])])
    totals = aggregate(tmp_path, ["a"], contextual=["a"])["total"]
    assert totals["simulation"]["passed"] == 0 and totals["simulation"]["total"] == 2
    assert totals["unassociated_summaries"] == 1
    assert totals["context"]["passed"] == 1 and totals["context"]["total"] == 2
    assert totals["brain"]["passed"] == totals["brain"]["total"] == 3
    assert totals["all_recorded_brain"]["total"] == 4
    assert totals["sync"]["passed"] == 2 and totals["sync"]["total"] == 3
    write("manual",[dict(task=11,semantics="blocked",note="Missing reference")])
    report = aggregate(tmp_path, ["a"])
    assert report["total"]["brain"]["total"] == 2
    assert report["evidence"][0]["grading"]["automatic"] == "ok"
    write("manual",[dict(task=41,semantics="ok",note="stale")])
    with pytest.raises(ValueError,match="missing task"):
        aggregate(tmp_path, ["a"])
    write("manual",[])
    items[1]["control"][0]["request"]="arm1"
    write("evidence",items)
    with pytest.raises(ValueError,match="duplicate simulator"):
        aggregate(tmp_path, ["a"])
