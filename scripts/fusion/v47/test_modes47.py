"""Offline replay at AgentService.execute. No real model, gateway or actuator.

source scripts/fusion/v47/env.sh
mkdir -p "$W/modes"
TMPDIR="$W/modes" python -m pytest -q -p no:cacheprovider \
  --basetemp="$W/modes/replay" "$D/test_modes47.py"
"""

import json
from base64 import b64encode
from contextlib import closing, nullcontext
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from brain_tests.test_v4_planner import LayoutFake, batch_points, plan, rgb, skill
from robot_agent_brain.context_v3.manifest import reader, view
from robot_agent_brain.v4 import runtime, vision
from robot_agent_brain.v4.truth import SimulationTruthProvider
from robot_agent_brain.web.protocol import PhotoTask, StartTask, digest
from robot_agent_brain.web.service import AgentService
from robot_agent_brain.web.task_store import TaskStore


def forbidden(*args, **kwargs):
    pytest.fail("entered simulation-only C+D, truth projection or execution")


class Camera:
    camera_id = 5
    scene = None
    image = rgb()

    def capture(self, req, *, include_projections):
        assert not include_projections and (req.width, req.height) == (100, 80)
        return SimpleNamespace(
            camera_id=5, rgb=self.image, instance_boxes=["SENTINEL_projection"]
        )


def scene():
    return {
        "scene_schema_version": 1,
        "scene_id": 41,
        "scene_version": 1,
        "scene_name": "SENTINEL_scene",
        "scene_config": {"arm_count": 1},
        "objects": [
            {
                "object_id_in_scene": 5,
                "object_name_in_scene": "camera",
                "components": [
                    {"component_type": "Transform", "properties": {}},
                    {
                        "component_type": "Camera",
                        "properties": {"resolution": [100, 80]},
                    },
                ],
            },
            {
                "object_id_in_scene": 151,
                "object_name_in_scene": "SENTINEL_hidden",
                "components": [
                    {"component_type": "Transform", "properties": {}},
                    {
                        "component_type": "MetadataRef",
                        "properties": {"type": "model", "path": "$LIBRARY_SERVER/28"},
                    },
                ],
            },
        ],
    }


class Replay(LayoutFake):
    def __init__(self):
        super().__init__([batch_points()])
        self.requests = []

    def web_task(self, tid):
        return nullcontext()

    def _call(self, stage, prompt, content, schema, **kwargs):
        assert stage in {"observation_v8", "task_skills", "placement-1"}
        data = json.loads(content[0]["text"])
        request = [stage, prompt, content, schema, kwargs]
        for forbidden_key in (
            "SENTINEL",
            "object_id_in_scene",
            "scene_config",
            "asset_catalog",
            "scene_edit",
            "scene_query",
            "scene_layout",
            "instance_boxes",
        ):
            assert forbidden_key not in str(request)
        self.requests.append(
            {"stage": stage, "payload": data, "request_sha256": digest(request)}
        )
        return super()._call(stage, prompt, content, schema, **kwargs)


def replay(folder, mode, patch):
    folder.mkdir()
    # Fix only per-frame UUID randomness. Request/session IDs stay independent.
    ids = count(1)
    patch.setattr(vision, "uuid4", lambda: UUID(int=next(ids)))
    for obj, key in [
        (reader, "read"),
        (view, "build"),
        (SimulationTruthProvider, "evidence"),
        (runtime, "projected_frame"),
    ]:
        patch.setattr(obj, key, forbidden)

    camera = Camera()
    model = Replay()
    trace = []
    with closing(TaskStore(folder / "jobs.db")) as db:
        sid = db.activate("browser", runtime_mode=mode)
        stub = SimpleNamespace(
            tasks=db,
            app=SimpleNamespace(provider=model),
            output=folder,
            _bind=(lambda _: SimpleNamespace(platform=camera))
            if mode == "sim_vision"
            else forbidden,
            _execute_task=forbidden,
            decomposition=forbidden,
            _run_step=forbidden,
        )

        def run(command, answer, expected, memory_size):
            model.task = answer
            common = {
                "sessionID": sid,
                "browserID": "browser",
                "command": command,
                "clientRequestID": f"turn-{len(trace)}",
                "runtime_mode": mode,
            }
            if mode == "real":
                photo = b64encode(camera.image).decode() if camera.image else "!"
                request = PhotoTask(**common, camera_id=5, image_base64=photo)
            else:
                request = StartTask(
                    **common, scene=scene(), sceneDigest=digest(scene())
                )
            record, fresh = db.submit(request)
            assert fresh
            start = len(model.calls)
            assert AgentService.execute(stub, record["id"]) == []
            assert db.submit(request)[1] is False
            assert camera.scene is None
            result = db.get(record["id"])["result"]
            assert result["runtime_mode"] == mode and result["outcome"] == expected, (
                result
            )
            assert result["executed"] is False and result["dispatchable"] is False
            calls = model.calls[start:]
            item = {
                "instruction": command,
                "outcome": expected,
                "calls": calls,
                "requests": model.requests[start:],
            }
            trace.append(item)
            if expected == "failed":
                assert not calls and not result.get("task_skills")
                item["error"] = result["error"]
                return
            assert calls == [
                "observation_v8",
                "placement-1" if result["visual_placement"] else "task_skills",
            ]
            history = item["requests"][0]["payload"]["memory"]
            assert len(history) == memory_size
            assert all(m["executed"] is False for m in history)
            assert all(
                k not in str(history)
                for k in ("observation_id", "predicted", "bbox_2d")
            )
            if calls[-1] == "task_skills":
                assert item["requests"][1]["payload"]["operation_memory"] == history
                assert result["task_skills"] == answer.get("decision", answer)["skills"]
            preview = Path(result["_artifact_paths"]["preview"])
            item["bundle"] = json.loads(preview.read_text())
            assert (
                item["bundle"]["dispatchable"] is False
                and item["bundle"]["executed"] is False
            )
            assert not (preview.parent / "commands.json").exists()
            assert (preview.parent / "manifest.json").is_file()

        def move(item):
            return plan(skill("PickAndPlace", item=item, target=3, relation="inside"))

        run("把甲放进容器里", move(1), "plan_ready", 0)
        run("改成乙", {"user_turn": "改成乙", "decision": move(2)}, "plan_ready", 1)
        run(
            "取消",
            {"user_turn": "取消", "decision": {"status": "cancel", "skills": []}},
            "answered",
            2,
        )
        run("请用机械臂把工具摆成一个向右倾斜的构图", None, "plan_ready", 0)
        assert [s["item"] for s in trace[-1]["bundle"]["task_skills"]] == [2, 1]
        camera.image = None
        run("抓起甲", None, "failed", 0)
        assert not list(folder.rglob("commands.json"))
    (folder / "trace.json").write_text(json.dumps(trace, indent=2, ensure_ascii=False))
    return trace


@pytest.mark.parametrize("mode", ["sim_vision", "real"])
def test_visual_context_isolation(mode, tmp_path, monkeypatch):
    with monkeypatch.context() as guard:
        baseline = replay(tmp_path / "baseline", mode, guard)
    from policy47 import activate

    with activate(), monkeypatch.context() as guard:
        candidate = replay(tmp_path / "v47", mode, guard)
    assert candidate == baseline


@pytest.mark.parametrize("mode", ["sim_truth", "sim_vision", "real"])
def test_shortcut_exception(mode, tmp_path, monkeypatch):
    """Stop at preset dispatch, with neither controller nor model installed."""
    from policy47 import activate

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
