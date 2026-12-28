"""30 HTTP sessions with deliberately unavailable model dependencies and bound evidence."""

import asyncio
import base64
import contextlib
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_reliability_r1_public import SECRET, assert_locale
from test_v4_planner import Fake, plan, rgb, skill
from test_web_service import configured

from robot_agent_brain.models.qwen_http import QwenProviderError
from robot_agent_brain.web.protocol import digest
from robot_agent_brain.web.service import create_http_app


def envelope(session, mode, browser, key, message):
    data = {
        "command": message,
        "browserID": "b",
        "sessionID": session,
        "runtime_mode": mode,
        "clientRequestID": key,
    }
    if mode == "real":
        data.update(image_base64=base64.b64encode(rgb()).decode(), camera_id=5)
    else:
        data.update(scene=browser.world(), sceneDigest=digest(browser.world()))
    return data


async def submit(client, payload):
    response = await client.post("/startTask", json=payload)
    assert response.status == 200, await response.text()
    return (await response.json())["taskID"]


async def read(client, i, endpoint="Result"):
    reply = await client.get(f"/queryTask{endpoint}?taskID={i}")
    assert reply.status in {200, 202}, await reply.text()
    packet = await reply.json()
    assert packet["taskID"] == i
    return packet


async def terminal(client, service, payload):
    i = await submit(client, payload)
    await asyncio.wait_for(service.queue.join(), 6)
    assert (await read(client, i, "State"))["terminal"]
    return await read(client, i)


@pytest.mark.parametrize("mode", ["sim_truth", "sim_vision", "real"])
@pytest.mark.parametrize(
    "case",
    [
        "duplicate",
        "conflict",
        "wrong_mode",
        "wrong_evidence",
        "retry_zh",
        "retry_en",
        "status_resume",
        "cancel",
        "new_task",
        "double_failure",
    ],
)
def test_same_http_recovery_contract_across_modes(tmp_path, monkeypatch, mode, case):
    async def scenario():
        svc, browser = configured(tmp_path)
        visual = mode != "sim_truth"
        planner = Fake(plan(skill("PickAndPlace", target=3, relation="inside")))
        planner.web_task = lambda tid: contextlib.nullcontext()
        frame = SimpleNamespace(rgb=rgb(), camera_id=5, instance_boxes=["SENTINEL"])
        if visual:
            svc.app.provider = planner
            # The tiny Browser fixture has no arm meshes. Declare its test
            # platform capacity separately from the deliberately private frame.
            monkeypatch.setattr("robot_agent_brain.v4.runtime.scene_arm_count", lambda scene: 1)
            monkeypatch.setattr("robot_agent_brain.v4.runtime.rgb_frame", lambda p, scene: frame)
        async with TestClient(TestServer(create_http_app(svc))) as client:
            ctx = await (await client.post("/sessions", json={"browserID": "b", "runtime_mode": mode})).json()
            sid = ctx["sessionID"]
            assert ctx["runtime_mode"] == mode
            command = "把第一个工具放进容器" if visual else "把苹果向右移动10厘米"
            en = case == "retry_en"
            if en:
                command = "Put the first tool in the tray" if visual else "Move the apple 10 cm right"
            data = envelope(sid, mode, browser, "first", command)

            async def say(key, message, **extra):
                p = envelope(sid, mode, browser, key, message)
                return await terminal(client, svc, dict(p, **extra))

            if case in {"duplicate", "conflict", "wrong_mode", "wrong_evidence"}:
                if case in {"wrong_mode", "wrong_evidence"}:
                    invalid = dict(data)
                    if case == "wrong_mode":
                        invalid.update(runtime_mode="real" if mode != "real" else "sim_truth")
                    elif mode == "real":
                        invalid.update(scene=browser.world(), sceneDigest=digest(browser.world()))
                    else:
                        invalid.update(image_base64="Zg==")
                    denial = await client.post("/startTask", json=invalid)
                    assert denial.status in {400, 409, 422}
                    assert not svc.tasks.busy()
                ok = await terminal(client, svc, data)
                if case == "duplicate":
                    assert await terminal(client, svc, data) == ok
                if case == "conflict":
                    conflict = await client.post("/startTask", json=dict(data, command="抓取香蕉"))
                    assert conflict.status == 409
                    assert (await read(client, ok["taskID"])) == ok
            else:
                calls = []
                name = "_call" if visual else "_maybe_recover"
                target = planner if visual else svc
                original = getattr(target, name)

                def offline(*args, **kw):
                    calls.append(args[0] if visual else args[1].command)
                    if len(calls) <= (2 if case == "double_failure" else 1):
                        raise QwenProviderError(SECRET, code="model_unavailable")
                    return original(*args, **kw)

                monkeypatch.setattr(target, name, offline)
                failed = await terminal(client, svc, data)
                assert failed["outcome"] == "failed", failed
                assert failed["recovery"]["can_retry"] and not failed["executed"]
                assert_locale(failed["reply"], "en-US" if en else "zh-CN")
                assert (await read(client, failed["taskID"], "FailureReason"))["failureReason"] == failed[
                    "reply"
                ]
                assert "raw-token" not in str(failed)
                assert not browser.receipt
                if case == "status_resume":
                    for n in range(2):
                        paused = await say(f"status{n}", "查看进度")
                        assert paused["outcome"] == "answered" and paused["recovery"]["can_retry"]
                        assert len(calls) == 1
                if case == "double_failure":
                    again = await say("second", "重试")
                    assert again["recovery"]["can_retry"]
                    assert again["recovery"]["source_task"] == failed["taskID"]
                if case == "cancel":
                    cancelled = await say("cancel", "取消")
                    assert cancelled["status"] == "cancel"
                    assert len(calls) == 1 and not browser.receipt
                    if visual:
                        assert not svc.tasks.operation_memory(sid, cancelled["taskID"] + 1)
                if case in {"cancel", "new_task"}:
                    ok = await say("new", command, new_task=True)
                    assert not ok["recovery"].get("source_task")
                else:
                    ok = await say("resume", "continue" if en else "继续")
                    assert ok["recovery"]["source_task"] == failed["taskID"], ok
                    if visual:
                        assert svc.tasks.operation_memory(sid, ok["taskID"] + 1)[-1]["goal"] == command
                    else:
                        assert calls[-1] == command
                assert await read(client, failed["taskID"]) == failed

            assert ok["runtime_mode"] == mode
            if visual:
                assert ok["outcome"] == "plan_ready", ok
                assert not ok["dispatchable"] and not ok["executed"]
                assert planner.calls == ["observation_v8", "task_skills"]
                assert not browser.receipt and not browser.trajectories
            else:
                assert ok["outcome"] == "scene_updated", ok
                assert browser.calls.count(("POST", "/commitWorld")) == 1
            assert not svc.tasks.binding(sid)["uncertain"]

    asyncio.run(scenario())
