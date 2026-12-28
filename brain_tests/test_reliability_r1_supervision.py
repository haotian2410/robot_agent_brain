"""30 service supervision and concurrency tests using loopback only."""

import asyncio
import json
import multiprocessing
import sqlite3
import threading

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_reliability_r1_modes import envelope, read, submit, terminal
from test_reliability_r1_public import assert_locale
from test_v4_planner import detected, plan, skill
from test_web_service import configured

from robot_agent_brain.config import BrainConfig
from robot_agent_brain.web.service import AgentService, create_http_app


async def wait_for(predicate, timeout=8):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def create_session(client, mode):
    response = await client.post("/sessions", json={"browserID": "b", "runtime_mode": mode})
    assert response.status == 200, await response.text()
    return (await response.json())["sessionID"]


@pytest.mark.parametrize("lang", ["zh-CN", "en-US"])
@pytest.mark.parametrize(
    "fault",
    [
        "parallel",
        "runner_cancel",
        "claim_io",
        "lost_offer",
        "queue_expired",
        "overload",
        "late_job",
        "locked",
        "recovery_io",
    ],
)
def test_durable_admission_and_supervision(tmp_path, monkeypatch, lang, fault):
    async def scenario():
        svc, world = configured(tmp_path)
        policy = svc.config.reliability
        if fault == "overload":
            policy.queue_limit = 1
        if fault == "queue_expired":
            policy.queue_timeout = 0.01
        started, release, stopped = (threading.Event() for _ in range(3))
        async with TestClient(TestServer(create_http_app(svc))) as client:
            sid = await create_session(client, "sim_truth")
            cmd = "Move the apple 10 cm right" if lang == "en-US" else "把苹果向右移动10厘米"
            data = envelope(sid, "sim_truth", world, "one", cmd)
            status = svc.tasks.status
            supervisor = svc.supervisor
            if fault == "parallel":
                ids = await asyncio.gather(*[submit(client, data) for _ in range(12)])
                assert len(set(ids)) == 1
                i = ids[0]
            elif fault == "runner_cancel":
                await wait_for(lambda: supervisor.loops)
                old = supervisor.loops[0]
                old.cancel()
                await wait_for(lambda: old not in supervisor.loops)
                assert supervisor.failures == 1
                i = await submit(client, data)
            elif fault == "claim_io":
                claim = svc.tasks.claim

                def unavailable(key):
                    monkeypatch.setattr(svc.tasks, "claim", claim)
                    raise sqlite3.OperationalError("database is locked")

                monkeypatch.setattr(svc.tasks, "claim", unavailable)
                i = await submit(client, data)
                await wait_for(lambda: supervisor.failures)
            elif fault in {"lost_offer", "queue_expired", "overload"}:
                deliver = supervisor.offer
                monkeypatch.setattr(supervisor, "offer", lambda k: None)
                i = await submit(client, data)
                assert status(i)["phase"] == "queued"
                assert await submit(client, data) == i
                if fault == "overload":
                    other = await create_session(client, "sim_truth")
                    response = await client.post("/startTask", json=dict(data, sessionID=other))
                    assert response.status == 429
                    assert_locale((await response.json())["error"]["message"], lang)
                elif fault == "queue_expired":
                    await wait_for(lambda: status(i)["terminal"])
                    assert (await read(client, i))["error"]["code"] == "queue_timeout"
                    assert not world.receipt
                    policy.queue_timeout = 10
                    monkeypatch.setattr(supervisor, "offer", deliver)
                    i = await submit(client, dict(data, clientRequestID="two"))
                monkeypatch.setattr(supervisor, "offer", deliver)
            elif fault == "locked":
                lock = sqlite3.connect(svc.tasks.path)
                try:
                    lock.execute("BEGIN IMMEDIATE")
                    response = await client.post("/startTask", json=data)
                    assert response.status == 503
                    assert_locale((await response.json())["error"]["message"], lang)
                    assert not svc.tasks.busy()
                finally:
                    lock.rollback()
                    lock.close()
                i = await submit(client, data)
            else:
                execute = svc.execute

                def stall(i):
                    started.set()
                    try:
                        if fault == "late_job":
                            assert release.wait(timeout=5)
                            return execute(i)
                        raise RuntimeError("private failure")
                    finally:
                        stopped.set()

                if fault == "late_job":
                    policy.stall_timeout = 0.35
                else:
                    original = svc.tasks.interrupt

                    def fail_save(*args, **kwargs):
                        monkeypatch.setattr(svc.tasks, "interrupt", original)
                        raise sqlite3.OperationalError("busy")

                    monkeypatch.setattr(svc.tasks, "interrupt", fail_save)
                monkeypatch.setattr(svc, "execute", stall)
                try:
                    i = await submit(client, data)
                    await wait_for(started.is_set)
                    if fault == "late_job":
                        assert (await read(client, i, "State"))["state_detail"]
                        assert await submit(client, data) == i
                        conflict = await client.post(
                            "/startTask", json=dict(data, clientRequestID="competing")
                        )
                        assert conflict.status == 409
                    await wait_for(lambda: status(i)["terminal"])
                    failed = await read(client, i)
                    assert failed["error"]["code"] == (
                        "worker_timeout" if fault == "late_job" else "worker_failed"
                    )
                    assert failed["recovery"]["can_retry"]
                    assert_locale(failed["reply"], lang)
                finally:
                    release.set()
                    monkeypatch.setattr(svc, "execute", execute)
                    policy.stall_timeout = 10.0
                await wait_for(stopped.is_set)
                assert await read(client, i) == failed
                assert not world.receipt
                i = await submit(
                    client,
                    dict(data, clientRequestID="resume", command="继续" if lang == "zh-CN" else "continue"),
                )
            await wait_for(lambda: status(i)["terminal"])
            await asyncio.wait_for(svc.queue.join(), 2)
            final = await read(client, i)
            assert final["outcome"] == "scene_updated", final
            assert not svc.tasks.busy() and not supervisor.pending_writes
            assert world.calls.count(("POST", "/commitWorld")) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("lang", ["zh-CN", "en-US"])
@pytest.mark.parametrize("fault", ["kill", "parallel", "malformed", "offline", "trickle", "idle_death"])
def test_process_death_watchdog_and_replacement_over_http(tmp_path, lang, fault):
    """Real spawn, HTTP and SQLite. Only the local model transport is simulated."""

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []
        original = set(multiprocessing.active_children())

        def workers():
            return [
                p for p in set(multiprocessing.active_children()) - original if p.name == "brain-task-worker"
            ]

        async def model(request):
            payload = await request.json()
            stage = payload["response_format"]["json_schema"]["name"]
            calls.append(stage)
            nth = len(calls)
            started.set()
            if nth == 1 and fault in {"kill", "parallel"}:
                await asyncio.wait_for(release.wait(), 30)
            if nth == 1 and fault == "trickle":
                # A read-timeout alone cannot stop a stream dripping bytes.
                stream = web.StreamResponse(headers={"Content-Type": "application/json"})
                await stream.prepare(request)
                try:
                    while not release.is_set():
                        await stream.write(b" ")
                        await asyncio.sleep(0.02)
                except ConnectionError:
                    pass
                return stream
            if nth < 3 and fault == "offline":
                return web.json_response({"error": "internal"}, status=503)
            if nth == 1 and fault == "malformed":
                return web.Response(body=b"{")
            content = (
                detected()
                if stage == "observation_v8"
                else plan(skill("PickAndPlace", target=3, relation="inside"))
            )
            fields = payload["response_format"]["json_schema"]["schema"].get("properties", {})
            if "user_turn" in fields:
                content = {"user_turn": fields["user_turn"]["const"], "decision": content}
            return web.json_response(
                {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]}
            )

        model_app = web.Application()
        model_app.router.add_post("/v1/chat/completions", model)
        async with TestServer(model_app) as mock:
            url = str(mock.make_url("/")).rstrip("/")
            cfg = BrainConfig(
                provider="qwen",
                planner="recipe",
                model="offline",
                base_url=url + "/v1",
                scene_id_bits=32,
                scene_platform_object_ids={0},
                output_dir=str(tmp_path),
                reliability={
                    "workers": 2 if fault == "parallel" else 1,
                    "complex_timeout": 0.4 if fault == "trickle" else 25,
                },
            )
            assert not cfg.execution_enabled
            svc = AgentService(cfg, gateway_url=url, ols_url=url)
            try:
                async with TestClient(TestServer(create_http_app(svc))) as client:
                    assert svc.supervisor.spec
                    sid = await create_session(client, "real")
                    message = (
                        "把第一个工具放进容器" if lang == "zh-CN" else "Put the first tool into the tray"
                    )
                    data = envelope(sid, "real", None, "r1", message)
                    i = await submit(client, data)
                    await asyncio.wait_for(started.wait(), 16)
                    assert await submit(client, data) == i
                    if fault == "kill":
                        assert len(workers()) == 1
                        workers()[0].kill()
                        await wait_for(lambda: svc.tasks.status(i)["terminal"])
                        release.set()
                    elif fault == "parallel":
                        assert (await read(client, i, "State"))["state_detail"]
                        other = await create_session(client, "real")
                        k = await submit(client, dict(data, sessionID=other))
                        await wait_for(lambda: svc.tasks.status(k)["terminal"], 16)
                        assert (await read(client, k))["outcome"] == "plan_ready"
                        assert not svc.tasks.status(i)["terminal"]
                        release.set()
                    await wait_for(lambda: svc.tasks.status(i)["terminal"], 12)
                    release.set()
                    first = await read(client, i)
                    assert_locale(first["reply"], lang)
                    assert not first["executed"] and not first["dispatchable"]
                    if fault in {"parallel", "malformed", "idle_death"}:
                        assert first["outcome"] == "plan_ready", first
                        if fault == "malformed":
                            assert calls == ["observation_v8", "observation_v8", "task_skills"]
                        if fault == "idle_death":
                            await asyncio.wait_for(svc.queue.join(), 2)
                            workers()[0].kill()
                            await wait_for(lambda: not workers())
                            second = await terminal(client, svc, dict(data, clientRequestID="new"))
                            assert second["outcome"] == "plan_ready"
                    else:
                        assert first["outcome"] == "failed" and first["recovery"]["can_retry"], first
                        if fault == "trickle":
                            assert first["error"]["code"] == "worker_timeout"
                        if fault == "offline":
                            assert calls == ["observation_v8"] * 2
                        resume = await submit(
                            client,
                            dict(
                                data,
                                clientRequestID="next",
                                command="继续" if lang == "zh-CN" else "continue",
                            ),
                        )
                        await wait_for(lambda: svc.tasks.status(resume)["terminal"], 16)
                        second = await read(client, resume)
                        assert second["outcome"] == "plan_ready", second
                        assert not second["executed"]
                        assert second["recovery"]["source_task"] == i
                    assert await read(client, i) == first
                    assert not svc.tasks.busy()
            finally:
                release.set()
            await wait_for(lambda: not workers())

    asyncio.run(scenario())
