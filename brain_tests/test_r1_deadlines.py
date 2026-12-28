"""R1 transport, migration and durable queue integrity checks."""

import asyncio
import json
import sqlite3
import time
from threading import Event

import pytest

pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer
from test_reliability_r1_public import assert_locale
from test_reliability_r1_store import claimed, payload
from test_reliability_r1_supervision import wait_for
from test_web_service import configured

from robot_agent_brain.reliability import AttemptExpired, current
from robot_agent_brain.web import recovery
from robot_agent_brain.web.service import create_http_app
from robot_agent_brain.web.task_store import TaskStore


@pytest.mark.parametrize("lang", ["zh-CN", "en-US"])
@pytest.mark.parametrize("path", ["startTask", "sessions", "resolveUncertain"])
def test_partial_upload_has_deadline_before_admission(tmp_path, path, lang):
    async def scenario():
        svc, browser = configured(tmp_path)
        svc.config.reliability.request_timeout = 0.15
        server = TestServer(create_http_app(svc))
        async with TestClient(server) as http:
            reader, writer = await asyncio.open_connection(server.host, server.port)
            try:
                writer.write(
                    (
                        f"POST /{path} HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept-Language: {lang}\r\n"
                        "Content-type: application/json\r\nContent-Length: 100\r\n\r\n{"
                    ).encode()
                )
                await writer.drain()
                headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
                assert headers.startswith(b"HTTP/1.1 408")
                n = next(
                    int(line.split(b":", 1)[1])
                    for line in headers.splitlines()
                    if line.lower().startswith(b"content-length:")
                )
                failure = json.loads(await asyncio.wait_for(reader.readexactly(n), 2))
                assert failure["error"]["code"] == "request_timeout"
                assert_locale(failure["error"]["message"], lang)
            finally:
                writer.close()
                await writer.wait_closed()
            assert not svc.tasks.busy() and not browser.receipt and not svc.tasks.sessions()
            response = await http.post("/sessions", json={"browserID": "b"})
            assert response.status == 200

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sim_truth", "sim_vision", "real"])
@pytest.mark.parametrize("damage", ["changed_command", "changed_session", "truncated"])
def test_mutated_queued_request_cannot_reach_any_planner(tmp_path, damage, mode):
    async def scenario():
        svc, browser = configured(tmp_path)
        sid = svc.tasks.activate("user", runtime_mode=mode)
        job = payload(sid, mode, scene=browser.world())
        row, _ = svc.tasks.submit(job, turn_locale=True, enqueue=True)
        content = row["payload"]
        if damage == "changed_session":
            content.update(sessionID="another")
        else:
            content.update(command="Unrelated instruction")
        raw = "{" if damage == "truncated" else json.dumps(content)
        with svc.tasks.db:
            svc.tasks.db.execute("UPDATE tasks SET payload=? WHERE id=?", (raw, row["id"]))
        async with TestClient(TestServer(create_http_app(svc))) as http:
            await wait_for(lambda: svc.tasks.status(row["id"])["terminal"])
            reply = await (await http.get("/queryTaskResult", params={"taskID": str(row["id"])})).json()
            assert reply["error"]["code"] == "task_payload_invalid"
            assert not reply["recovery"]["can_retry"] and not browser.calls
            assert not svc.tasks.busy()
            assert not svc.tasks.binding(sid)["uncertain"]
            assert recovery.ticket(svc.tasks, sid, row["id"] + 1) is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "outcome", ["failed", "answered", "scene_updated", "plan_ready", "clarification_required"]
)
def test_old_completed_tasks_survive_schema_upgrade(tmp_path, outcome):
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.executescript("""
    CREATE TABLE sessions(id TEXT PRIMARY KEY, browser TEXT NOT NULL, active INTEGER DEFAULT 0, uncertain INTEGER DEFAULT 0);
    CREATE TABLE tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL,
       request_key TEXT NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
       result TEXT, created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(session,request_key));
    INSERT INTO sessions VALUES('s','browser',1,0);
    """)
    item = {"outcome": outcome, "reply": "Original result.", "request_id": "preserved"}
    with old:
        old.execute("INSERT INTO tasks VALUES (1,'s','old','hash','{}','done',?,1,1)", (json.dumps(item),))
    old.close()
    for _ in range(2):
        store = TaskStore(path)
        assert not store.queued() and not store.busy()
        assert store.get(1)["terminal"] and store.get(1)["result"] == item
        assert not store.binding("s")["uncertain"]
        store.close()


@pytest.mark.parametrize("evidence", ["owner", "transaction_id", "control_request_id", "verified_receipts"])
def test_inconsistent_queue_entry_cannot_replay(tmp_path, evidence):
    path = tmp_path / "db"
    store = TaskStore(path)
    sid = store.activate("user")
    row, _ = store.submit(payload(sid), enqueue=True)
    with store.db:
        store.db.execute(f"UPDATE tasks SET {evidence}=? WHERE id=?", ("unexpected", row["id"]))
    store.close()
    store = TaskStore(path)
    assert store.get(row["id"])["terminal"]
    assert store.binding(sid)["uncertain"]
    assert not store.queued() and not store.busy()
    assert recovery.ticket(store, sid, row["id"] + 1) is None
    store.close()


@pytest.mark.parametrize("damage", ["missing_source", "bad_flag", "foreign", "payload", "nested"])
def test_malformed_recovery_pointer_cannot_block_restart(tmp_path, damage):
    path = tmp_path / "db"
    store = TaskStore(path)
    first = store.activate("user")
    foreign = claimed(store, payload(first))
    store.interrupt(foreign.identifier, "worker_failed", owner=foreign.owner)
    sid = store.activate("user")
    primary = claimed(store, payload(sid, key="main"))
    store.interrupt(primary.identifier, "worker_failed", owner=primary.owner)
    step = claimed(store, payload(sid, key="status", text="status"))
    pointer = {"can_retry": True, "source_task": primary.identifier}
    if damage == "bad_flag":
        pointer["can_retry"] = "false"
    elif damage == "foreign":
        pointer["source_task"] = foreign.identifier
    elif damage == "nested":
        pointer = ["bad"]
    with store.db:
        if damage == "missing_source":
            store.db.execute("DELETE FROM tasks WHERE id=?", (primary.identifier,))
        if damage == "payload":
            store.db.execute("UPDATE tasks SET payload='{}' WHERE id=?", (primary.identifier,))
    store.update(step.identifier, "任务完成", {"outcome": "answered", "recovery": pointer}, owner=step.owner)
    late = claimed(store, payload(sid, key="retry", text="continue"))
    store.close()
    store = TaskStore(path)
    assert not store.get(late.identifier)["result"]["recovery"]["can_retry"]
    assert not store.busy() and not store.queued()
    store.close()


def test_repeated_spurious_progress_is_bounded_and_fenced(tmp_path, monkeypatch):
    async def scenario():
        svc, browser = configured(tmp_path)
        svc.config.reliability.task_timeout = 0.28
        expired = Event()

        def loop(i):
            end = time.monotonic() + 2
            try:
                while time.monotonic() < end:
                    current().advance("planning")
                    time.sleep(0.035)
            except AttemptExpired:
                expired.set()

        monkeypatch.setattr(svc, "execute", loop)
        sid = svc.tasks.activate("user")
        async with TestClient(TestServer(create_http_app(svc))):
            row = svc.admit(payload(sid, scene=browser.world()))
            await wait_for(expired.is_set)
            result = svc.tasks.get(row["id"])["result"]
            assert result["error"]["code"] == "worker_timeout" and result["recovery"]["can_retry"]
            assert not browser.calls and not svc.tasks.busy()

    asyncio.run(scenario())


def test_rescue_backlog_is_bounded_on_a_locked_database(tmp_path, monkeypatch):
    svc, _ = configured(tmp_path)
    sup = svc.supervisor
    sup.pending_writes = {i: ("worker_timeout", "lost") for i in range(32)}
    calls = []

    def busy(identifier, *args, **kwargs):
        calls.append(identifier)
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(svc.tasks, "interrupt", busy)
    assert sup._scan() is False and calls == [0] and len(sup.pending_writes) == 32
    svc.tasks.close()
    svc.catalog_client.close()
    svc.probe_client.close()
