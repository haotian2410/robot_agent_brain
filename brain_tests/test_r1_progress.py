"""Progress polls must not evict visual goals or restore a cancelled goal."""

import asyncio
import contextlib
from types import SimpleNamespace

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_reliability_r1_modes import envelope, terminal
from test_v4_planner import Fake, plan, rgb, skill
from test_web_service import configured

from robot_agent_brain.web.protocol import PhotoTask
from robot_agent_brain.web.service import create_http_app
from robot_agent_brain.web.task_store import TaskStore


def bound_browser(tmp_path):
    service, browser = configured(tmp_path)
    adapter_factory = service.platform_override

    def bound(binding):
        # Production Gateway binds both the browser and Brain session.
        adapter = adapter_factory(binding)
        adapter.session_id = binding["id"]
        return adapter

    service.platform_override = bound
    return service, browser


@pytest.mark.parametrize("mode", ["sim_vision", "real"])
def test_long_visual_progress_and_cancel(tmp_path, monkeypatch, mode):
    async def scenario():
        svc, browser = bound_browser(tmp_path)
        planner = Fake(plan(skill("PickAndPlace", target=3, relation="inside")))
        planner.web_task = lambda tid: contextlib.nullcontext()
        frame = SimpleNamespace(rgb=rgb(), camera_id=5, instance_boxes=["PRIVATE"])
        svc.app.provider = planner
        monkeypatch.setattr(
            "robot_agent_brain.v4.runtime.scene_arm_count", lambda scene: 1
        )
        monkeypatch.setattr(
            "robot_agent_brain.v4.runtime.rgb_frame", lambda p, scene: frame
        )
        async with TestClient(TestServer(create_http_app(svc))) as client:
            ctx = await (
                await client.post(
                    "/sessions", json={"browserID": "b", "runtime_mode": mode}
                )
            ).json()
            sid = ctx["sessionID"]

            async def say(i, cmd):
                submitted = envelope(sid, mode, browser, str(i), cmd)
                result = await terminal(client, svc, submitted)
                if i and mode == "sim_vision":
                    assert result["sceneDigest"] == submitted["sceneDigest"]
                    assert result["scene_version"] == submitted["scene"]["scene_version"]
                    assert result["commitReceipts"] == []
                if mode == "real":
                    assert not result.get("sceneDigest")
                return result

            goal = "Put the tool into the tray."
            first = await say(0, goal)
            assert first["outcome"] == "plan_ready"
            for j in range(1, 14):
                answer = await say(j, "status" if j % 2 else "任务进度")
                assert answer["outcome"] == "answered" and not answer["executed"]
                assert answer["recovery"] == {
                    "state": "planned_only",
                    "can_retry": False,
                }
                assert ("preview" if j % 2 else "预览") in answer["reply"]
                memory = svc.tasks.operation_memory(sid, answer["taskID"] + 1)
                assert len(memory) == 1 and memory[0]["goal"] == goal
                assert not memory[0]["executed"] and "PRIVATE" not in str(memory)
            cancelled = await say(14, "cancel")
            assert (
                cancelled["status"] == "cancel"
                and cancelled["recovery"]["state"] == "cancelled"
            )
            cleared = await say(15, "任务进度")
            assert (
                "没有" in cleared["reply"]
                and cleared["recovery"]["state"] == "completed"
            )
            assert planner.calls == ["observation_v8", "task_skills"]
            assert not browser.receipt and not browser.trajectories

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "fault", ["offline", "browser", "cache", "playing", "unbound", "changed", "exception"]
)
@pytest.mark.parametrize("message", ["cancel", "任务进度"])
def test_camera_short_reply_never_certifies_an_unverified_scene(tmp_path, fault, message):
    async def scenario():
        svc, browser = bound_browser(tmp_path)
        browser.fault = fault
        original = svc.platform_override
        budgets = []

        def with_fault(binding):
            adapter = original(binding)
            if fault == "unbound":
                adapter.session_id = None
            if fault in {"offline", "exception"}:

                def disconnect(**kwargs):
                    budgets.append(kwargs.get("timeout"))
                    if fault == "offline":
                        raise httpx.ReadTimeout("offline")
                    raise RuntimeError("private diagnostic")

                adapter.read_live = disconnect
            return adapter

        svc.platform_override = with_fault
        async with TestClient(TestServer(create_http_app(svc))) as client:
            ctx = await (
                await client.post(
                    "/sessions", json={"browserID": "b", "runtime_mode": "sim_vision"}
                )
            ).json()
            data = envelope(ctx["sessionID"], "sim_vision", browser, "1", message)
            if fault == "changed":
                browser.scene = browser.scene.model_copy(
                    update={"scene_version": browser.scene.scene_version + 1}
                )
            result = await terminal(client, svc, data)
            assert result["status"] == ("cancel" if message == "cancel" else "progress")
            assert result["reply"] and "private diagnostic" not in str(result)
            assert not result.get("sceneDigest") and not result["executed"]
            assert not result.get("commitReceipts")
            assert all(method == "GET" for method, _ in browser.calls)
            if fault in {"offline", "exception"}:
                assert budgets == [2.0]

    asyncio.run(scenario())


@pytest.mark.parametrize("end", ["new_task", "cancel", "malformed", "no_reset"])
def test_visual_history_bound_counts_goals_across_restart(tmp_path, end):
    with contextlib.closing(TaskStore(tmp_path / "tasks")) as db:
        sid = db.activate("test", runtime_mode="real")

        def write(cmd, status, *, new=False):
            item = PhotoTask(
                browserID="test",
                sessionID=sid,
                clientRequestID=cmd,
                camera_id=5,
                image_base64="data",
                command=cmd,
                new_task=new,
            )
            row, created = db.submit(item)
            assert created
            result = dict(
                status=status, outcome="plan_ready" if status == "ready" else "answered"
            )
            if status == "clarify":
                result.update(question="Which one?", outcome="clarification_required")
            return row["id"] if db.update(row["id"], "done", result) else None

        for j in range(11):
            write(f"goal-{j}", "ready")
        last = write("narrow", "clarify")
        for j in range(20):
            write(f"poll-{j}", "progress")
    with contextlib.closing(TaskStore(tmp_path / "tasks")) as db:
        before = db.operation_memory(sid, last + 21)
        assert len(before) == 8 and before[0]["goal"] == "goal-4"
        assert before[-1]["question"] == "Which one?"
        if end == "cancel":
            write("stop", "cancel")
        elif end == "new_task":
            write("independent", None, new=True)
        elif end == "malformed":
            broken = write("invalid", "progress")
            with db.db:
                db.db.execute(
                    "UPDATE tasks SET result=? WHERE id=?", ("not-json", broken)
                )
        final = write("next", "ready")
        result = db.operation_memory(sid, final + 1)
        assert len(result) == (8 if end == "no_reset" else 1)
        assert result[-1]["goal"] == "next"
