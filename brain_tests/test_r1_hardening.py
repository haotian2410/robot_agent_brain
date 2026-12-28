"""R1 follow-ups from replay with real models, outside the 360-case matrix."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer
from test_reliability_r1_inference import attempt, response
from test_reliability_r1_public import SECRET
from test_reliability_r1_store import claimed, payload
from test_web_service import configured

from robot_agent_brain.models.qwen_http import QwenHTTPProvider, QwenProviderError
from robot_agent_brain.reliability import supervising
from robot_agent_brain.web import recovery, replies
from robot_agent_brain.web.protocol import PhotoTask, SessionRequest, StartTask, digest
from robot_agent_brain.web.service import create_http_app
from robot_agent_brain.web.supervisor import BoundedProbes
from robot_agent_brain.web.task_store import TaskStore


@pytest.mark.parametrize(
    "status,reason,count",
    [(400, "model_input_limit", 1), (500, "model_capacity", 2), (503, "model_capacity", 2)],
)
def test_model_capacity_never_looks_like_table_space(status, reason, count, monkeypatch):
    paused = []
    monkeypatch.setattr("robot_agent_brain.models.qwen_http.time.sleep", paused.append)

    def overloaded(_):
        return httpx.Response(status, json={"error": {"message": "Context size has been exceeded."}})

    provider = QwenHTTPProvider("http://localhost/v1", "local", transport=httpx.MockTransport(overloaded))
    job, _ = attempt()
    with supervising(job), pytest.raises(QwenProviderError) as failure:
        provider._call("context_decomposition", "rules", "test", {"type": "object"})
    assert failure.value.code == reason
    assert len(provider.calls) == count and len(paused) == count - 1
    assert all(row["error_code"] == reason for row in provider.calls)
    result = {"outcome": "failed", "error": {"code": reason}}
    assert replies.technical(result) == (count == 2)
    assert "容量" in replies.render(result, "zh-CN")["reply"]
    assert "capacity" in replies.render(result, "en-US")["reply"]


def test_recovered_capacity_no_extra_call(monkeypatch):
    calls = []
    monkeypatch.setattr("robot_agent_brain.models.qwen_http.time.sleep", lambda _: None)

    def serve(req):
        calls.append(req.content)
        if len(calls) == 1:
            return httpx.Response(500, json={"error": {"message": "KV cache is full"}})
        return response('{"ok": true}')

    model = QwenHTTPProvider("http://localhost/v1", "local", transport=httpx.MockTransport(serve))
    with supervising(attempt()[0]):
        assert model._call("task_understanding", "system", "input", {"type": "object"}) == {"ok": True}
    assert len(calls) == 2 and calls[0] == calls[1]
    assert model.calls[-1]["retry_reason"] == "model_capacity"


@pytest.mark.parametrize("mode", ["sim_truth", "sim_vision", "real"])
@pytest.mark.parametrize("ctrl", ["status", "继续"])
def test_restart_during_retry_keeps_only_the_initial_goal(tmp_path, mode, ctrl):
    path = tmp_path / "db"
    store = TaskStore(path)
    sid = store.activate("user", runtime_mode=mode)
    goal = "Pick up the red cup"
    first = claimed(store, payload(sid, mode, "original", goal))
    store.interrupt(first.identifier, "worker_timeout", owner=first.owner)
    for i, text in enumerate((ctrl, "retry", "查看进度")):
        record = claimed(store, payload(sid, mode, f"redo-{i}", text))
        record.advance("planning")
        store.close()
        store = TaskStore(path)
        assert store.get(record.identifier)["payload"]["command"] == text
        assert store.get(record.identifier)["result"]["recovery"]["source_task"] == first.identifier
    resumed = claimed(store, payload(sid, mode, "recovered", "继续"))
    translated, answer = recovery.recover(SimpleNamespace(tasks=store), store.get(resumed.identifier), mode)
    assert answer is None and translated["payload"]["command"] == goal
    assert translated["retry_source"] == first.identifier
    assert store.update(resumed.identifier, "任务完成", {"outcome": "answered"}, owner=resumed.owner)
    assert recovery.ticket(store, sid, resumed.identifier + 1) is None
    store.close()


@pytest.mark.parametrize("control", ["cancel", "new_task", "changed_scene", "write"])
def test_second_restart_never_revives_unsafe_goal(tmp_path, control):
    store = TaskStore(tmp_path / "db")
    sid = store.activate("user")
    first = claimed(store, payload(sid))
    store.interrupt(first.identifier, "worker_timeout", owner=first.owner)
    task = payload(
        sid,
        key="ctrl",
        text="取消" if control == "cancel" else "continue",
        scene={"scene_id": 11, "objects": []} if control == "changed_scene" else None,
    )
    if control == "new_task":
        task.new_task = True
    job = claimed(store, task)
    if control == "write":
        job.advance("commit", effect="write", transaction="pending")
    store.close()
    store = TaskStore(tmp_path / "db")
    assert recovery.ticket(store, sid, job.identifier + 1) is None
    store.close()


@pytest.mark.parametrize("field", ["payload", "draft", "verified_receipts", "result"])
def test_bad_legacy_json_never_blocks_other_sessions(tmp_path, field):
    store = TaskStore(tmp_path / "db")
    sid = store.activate("user")
    a = claimed(store, payload(sid))
    if field == "result":
        store.update(a.identifier, "任务完成", {"outcome": "scene_updated"}, owner=a.owner)
    else:
        a.advance("commit", effect="write", transaction="x1")
    with store.db:
        store.db.execute(f"UPDATE tasks SET {field}='{{invalid' WHERE id=?", (a.identifier,))
    second = store.activate("user")
    pending = payload(second)
    store.submit(pending, enqueue=True)
    store.close()
    store = TaskStore(tmp_path / "db")
    try:
        row = store.get(a.identifier)
        assert row["terminal"] and not row["result"]["recovery"]["can_retry"]
        assert row["result"]["recovery"]["state"] == "reconciling"
        assert store.submit(pending, enqueue=True)[1] is False
        assert len(store.queued()) == 1 and store.claim(store.queued()[0])
    finally:
        store.close()


def test_public_wire_scrubs_nested_diagnostics_and_preserves_user_objects():
    legacy = {
        "outcome": "failed",
        "reply": SECRET,
        "error": {"code": "bad", "stage": SECRET},
        "_artifact_paths": {"debug": "/tmp/path"},
        "metrics": {
            "steps": [
                {
                    "message": SECRET,
                    "reason": SECRET,
                    "traceback": SECRET,
                    "state": "completed",
                    "object_name": "marker_pen_2",
                }
            ]
        },
    }
    clean = replies.public_view(replies.render(legacy, "zh-CN"))
    assert "raw-token" not in json.dumps(clean) and "_artifact_paths" not in clean
    assert clean["metrics"]["steps"] == [{"state": "completed", "object_name": "marker_pen_2"}]
    assert legacy["metrics"]["steps"][0]["reason"] == SECRET


@pytest.mark.parametrize("field", ["command", "image_base64"])
def test_real_blank_is_not_an_accepted_request(field):
    data = payload("s", mode="real").model_dump()
    data[field] = " \t\n "
    with pytest.raises(ValidationError):
        PhotoTask.model_validate(data)


def test_hung_probe_is_single_flight_and_does_not_pin_shutdown():
    probes = BoundedProbes()
    gate, started = Event(), Event()
    count = []

    def slow():
        started.set()
        count.append(1)
        assert gate.wait(3)
        return 1

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [
            job.result(timeout=2)
            for job in [pool.submit(probes.start, "gateway", slow, identity="b") for _ in range(32)]
        ]
    try:
        assert started.wait(1) and len(count) == len(set(futures)) == 1
        with pytest.raises(TimeoutError):
            probes.start("gateway", slow, identity="other")
        assert probes.start("planner", lambda: 3).result(0.5) == 3
    finally:
        gate.set()
        assert futures[0].result(1) == 1
    assert probes.start("gateway", lambda: 2, identity="b").result(1) == 2


@pytest.mark.parametrize("case", ["wrong_input", "wrong_output", "waiting", "bad_json", "unknown_execution"])
def test_uncertain_recovery_fences_exact_receipt(tmp_path, monkeypatch, case):
    svc, world = configured(tmp_path)
    sid = svc.activate(SessionRequest(browserID="b"))["sessionID"]
    svc.app.accept_browser_scene(sid, world.scene)
    row, _ = svc.tasks.submit(
        StartTask(
            command="test",
            sessionID=sid,
            browserID="b",
            clientRequestID="1",
            scene=world.scene,
            sceneDigest=digest(world.scene),
        )
    )
    result = {"outcome": "failed", "recovery_context": {"lease_state": "unknown", "transactionID": "tx1"}}
    if case == "unknown_execution":
        result["execution"] = {"request_id": "R", "effect": "unknown"}
    svc.tasks.update(row["id"], "任务失败", result, terminal=True, uncertain=True)
    svc.config.reliability.reconciliation_timeout = 0.25
    started, release = Event(), Event()
    factory = httpx.Client

    def reply(request):
        started.set()
        assert json.loads(request.content)["transactionID"] == "tx1"
        if case == "waiting":
            assert release.wait(3)
        if case == "bad_json":
            return httpx.Response(200, json=["not", "valid"])
        return httpx.Response(
            200,
            json={
                "state": "resolved",
                "sessionID": sid,
                "browserID": "b",
                "taskID": row["id"],
                "resolutionID": "ok",
                "transactionID": "tx2" if case == "wrong_output" else "tx1",
                "sceneDigest": digest(world.scene),
                "reason": SECRET,
            },
        )

    def mock_client(**kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(reply))
        return factory(**kwargs)

    monkeypatch.setattr("robot_agent_brain.web.service.httpx.Client", mock_client)

    async def scenario():
        async with TestClient(TestServer(create_http_app(svc))) as client:
            body = {
                "sessionID": sid,
                "browserID": "b",
                "transactionID": "wrong" if case == "wrong_input" else "tx1",
            }
            try:
                call = asyncio.ensure_future(client.post("/resolveUncertain", json=body))
                if case == "waiting":
                    assert await asyncio.to_thread(started.wait, 1)
                    assert (await client.post("/sessions", json={"browserID": "other"})).status == 200
                    assert not call.done()
                    other = await client.post("/resolveUncertain", json=body)
                    assert (await other.json())["reason"] == "recovery_in_progress"
                content = await (await call).json()
                assert "raw-token" not in json.dumps(content)
                assert content.get("state") != "resolved" and svc.tasks.binding(sid)["uncertain"]
                assert started.is_set() == (case not in {"wrong_input", "unknown_execution"})
            finally:
                release.set()

    asyncio.run(scenario())


@pytest.mark.parametrize("bad_ack", ["empty", "malformed", "array", "502", "conflicting", "session", "lost"])
def test_lost_commit_ack_uses_only_verified_readback(tmp_path, bad_ack):
    from test_web_gateway import Browser, adapter

    browser = Browser()
    platform = adapter(browser, tmp_path)
    platform.session_id = "s"
    platform.adopt(browser.scene)
    platform.client.close()

    def serve(request):
        response = browser.handle(request)
        if request.url.path == "/queryWorldCommit" and bad_ack == "lost":
            return httpx.Response(200, json={"status": "unknown"})
        if request.url.path != "/commitWorld":
            return response
        if bad_ack == "conflicting":
            return httpx.Response(200, json=dict(browser.receipt, scene_version=True))
        if bad_ack == "session":
            return httpx.Response(200, json=dict(browser.receipt, sessionID="different"))
        if bad_ack == "502":
            return httpx.Response(502, content=b"upstream")
        return httpx.Response(
            200, content={"malformed": b"{", "array": b"[]", "lost": b""}.get(bad_ack, b"{}")
        )

    platform.client = httpx.Client(transport=httpx.MockTransport(serve))
    try:
        candidate = browser.scene.model_copy(update={"scene_version": 1})
        if bad_ack in {"conflicting", "lost", "session"}:
            with pytest.raises(ValueError, match="gateway_commit_"):
                platform.load_scene(candidate)
            assert platform.scene.scene_version == 0 and platform.lease_uncertain
        else:
            assert platform.load_scene(candidate).scene_version == 1
            assert len(platform.receipts) == 1 and not platform.lease_uncertain
        assert browser.calls.count(("GET", "/queryWorldCommit")) == int(
            bad_ack not in {"conflicting", "session"}
        )
        assert browser.calls.count(("POST", "/commitWorld")) == 1
    finally:
        platform.client.close()


@pytest.mark.parametrize("case", ["resume", "new_session", "wrong_digest", "bad_receipt", "wrong_version"])
def test_reconcile_accepted_edit_after_exit_before_checkpoint(tmp_path, case, monkeypatch):
    svc, browser = configured(tmp_path)
    sid = svc.activate(SessionRequest(browserID="b"))["sessionID"]
    session = svc._bind(sid)
    svc.app.accept_browser_scene(sid, browser.scene)
    initial = session.scene
    task = StartTask(
        sessionID=sid,
        browserID="b",
        command="Move the first object",
        clientRequestID="one",
        scene=initial.raw_document(),
        sceneDigest=digest(initial),
    )
    job = claimed(svc.tasks, task)
    with supervising(job):
        job.advance("lease", effect="lease")
        # model_copy(update=...) on a lossless document only changes its
        # typed view. The submitted raw document must carry the new revision.
        candidate = session.platform.validate({**initial.raw_document(), "scene_version": 1})
        session.platform.load_scene(candidate)
    # Hard stop after a verified commit and before the session checkpoint.
    assert session.scene.scene_version == 0 and browser.scene.scene_version == 1
    svc.tasks.interrupt(job.identifier, "worker_failed", owner=job.owner)
    tx = browser.receipt["transactionID"]
    finished = svc.tasks.get(job.identifier)["result"]
    assert finished["commitReceipts"][-1]["transactionID"] == tx
    assert not finished["recovery"]["can_retry"]
    if case == "bad_receipt":
        browser.receipt["browserID"] = "other"
    svc.app.sessions.clear()
    svc.binding = None
    verify_calls = []
    factory = httpx.Client

    def resolve(req):
        data = json.loads(req.content)
        assert req.url.path == "/resolveUncertain" and data["transactionID"] == tx
        verify_calls.append(data)
        assert data["expected_digest"] == digest(browser.scene)
        return httpx.Response(
            200,
            json={
                "state": "resolved",
                "sessionID": sid,
                "taskID": job.identifier,
                "browserID": "b",
                "transactionID": tx,
                "resolutionID": "fresh-proof",
                "retired": case == "new_session",
                "scene_id": browser.scene.scene_id,
                "scene_version": 0 if case == "wrong_version" else 1,
                "scene_sub_version": 0,
                "sceneDigest": "a" * 64 if case == "wrong_digest" else digest(browser.scene),
            },
        )

    def make_client(**kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(resolve))
        return factory(**kwargs)

    monkeypatch.setattr("robot_agent_brain.web.service.httpx.Client", make_client)

    async def scenario():
        async with TestClient(TestServer(create_http_app(svc))) as client:
            data = {
                "sessionID": sid,
                "browserID": "b",
                "resolution": "new_session" if case == "new_session" else "resume",
            }
            result = await client.post("/resolveUncertain", json=data)
            answer = await result.json()
            resolved = case in {"resume", "new_session"}
            assert (answer["state"] == "resolved") == resolved, answer
            assert bool(svc.tasks.binding(sid)["uncertain"]) != resolved
            assert svc.tasks.get(job.identifier)["result"] == finished
            assert svc.app.store.load(sid).scene.scene_version == int(resolved)
            assert len(verify_calls) == int(case != "bad_receipt")
            if case == "new_session":
                assert svc.tasks.binding(sid)["retired"]
                response = await client.post("/sessions", json={"browserID": "b", "sessionID": sid})
                assert (await response.json())["error"]["code"] == "session_retired"
            if case == "resume":
                duplicate = await client.post("/startTask", json=task.model_dump(exclude_unset=True))
                assert (await duplicate.json())["taskID"] == job.identifier
                assert not svc.tasks.busy()
            assert browser.calls.count(("POST", "/commitWorld")) == 1

    asyncio.run(scenario())


def test_queue_monitor_itself_restarts_after_unexpected_cancel(tmp_path):
    from test_reliability_r1_modes import envelope, terminal

    svc, world = configured(tmp_path)

    async def scenario():
        async with TestClient(TestServer(create_http_app(svc))) as client:
            old = svc.worker
            old.cancel()
            async with asyncio.timeout(2):
                while svc.worker is old or not svc.supervisor.loops:
                    await asyncio.sleep(0.02)
            response = await client.post("/sessions", json={"browserID": "b"})
            sid = (await response.json())["sessionID"]
            request = envelope(sid, "sim_truth", world, "queued", "把苹果右移10厘米")
            res = await terminal(client, svc, request)
            assert res["outcome"] == "scene_updated"
            assert world.calls.count(("POST", "/commitWorld")) == 1
            assert not svc.tasks.busy() and svc.supervisor.failures == 1

    asyncio.run(scenario())
