"""Read-only mode boundary tests. No model, gateway or control connection.

Source v49/env.sh and use python -m pytest -p no:cacheprovider with a unique
--basetemp to preserve both generations of simulated dialogue and handoff files.
"""

from contextlib import closing
from types import SimpleNamespace

import pytest
from test_modes47 import forbidden, replay

from robot_agent_brain.v4 import runtime
from robot_agent_brain.web.protocol import StartTask, digest
from robot_agent_brain.web.service import AgentService
from robot_agent_brain.web.task_store import TaskStore


@pytest.mark.parametrize("mode", ["sim_vision", "real"])
def test_visual_mode_isolated(mode, tmp_path, monkeypatch):
    """Compare request hashes, memory, stages and previews to the unpatched service."""
    from policy49 import activate

    with monkeypatch.context() as guard:
        baseline = replay(tmp_path / "baseline", mode, guard)
    with activate(), monkeypatch.context() as guard:
        actual = replay(tmp_path / "v49", mode, guard)
    assert actual == baseline
    assert [item["outcome"] for item in actual] == [
        "plan_ready",
        "plan_ready",
        "answered",
        "plan_ready",
        "failed",
    ]


@pytest.mark.parametrize("mode", ["sim_truth", "sim_vision", "real"])
def test_preset_mode_boundary(mode, tmp_path, monkeypatch):
    """Only simulation modes allow presets. Stop before any command dispatcher."""
    from policy49 import activate

    with activate(), closing(TaskStore(tmp_path / "jobs.db")) as db:
        monkeypatch.setattr(runtime, "visual_task", forbidden)
        sid = db.activate("browser", runtime_mode=mode)
        args = {
            "sessionID": sid,
            "browserID": "browser",
            "command": "",
            "clientRequestID": "preset",
            "scene": {},
            "sceneDigest": digest({}),
            "quickCommandIds": ["a", "b"],
        }
        if mode == "real":
            with pytest.raises(ValueError, match="quick_command_input_conflict"):
                StartTask(**args, runtime_mode="real")
            with pytest.raises(ValueError, match="runtime_input_mismatch"):
                db.submit(StartTask(**args))
            return
        job, fresh = db.submit(StartTask(**args, runtime_mode=mode))
        assert fresh
        stub = SimpleNamespace(
            tasks=db, _execute_task=lambda _, row: row["payload"]["quickCommandIds"]
        )
        assert AgentService.execute(stub, job["id"]) == ["a", "b"]
