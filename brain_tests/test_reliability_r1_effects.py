"""40 partial-commit / post-processing faults. No external Gateway."""

import asyncio
import json

import pytest
from test_reliability_r1_store import claimed, payload
from test_web_gateway import Browser, adapter
from test_web_service import configured

from robot_agent_brain.reliability import supervising
from robot_agent_brain.web.protocol import SessionRequest, StartTask, digest
from robot_agent_brain.web.task_store import TaskStore


@pytest.mark.parametrize("prefix", [False, True], ids=["initial", "after-first-commit"])
@pytest.mark.parametrize(
    "fault",
    [
        "timeout",
        "unknown",
        "reject",
        "wrong_receipt",
        "partial",
        "readback",
        "journal",
        "after_journal",
        "fence",
        "none",
    ],
)
def test_commit_reconciliation_cannot_blindly_resubmit(tmp_path, monkeypatch, fault, prefix):
    store = TaskStore(tmp_path / "db")
    sid = store.activate("user")
    request = payload(sid)
    job = claimed(store, request)
    browser = Browser()
    platform = adapter(browser, tmp_path / "transactions")
    platform.adopt(browser.scene)
    with supervising(job):
        job.advance("lease", effect="lease")
        if prefix:
            platform.load_scene(browser.scene.model_copy(update={"scene_version": 1}))
        before = browser.scene.scene_version
        candidate = browser.scene.model_copy(update={"scene_version": before + 1})
        browser.fault = fault
        if fault == "readback":
            monkeypatch.setattr(platform, "read_live", lambda **kw: platform.scene)
        if fault in {"journal", "after_journal"}:
            write = platform._journal

            def fail_log(tx, value):
                if value["status"] == ("prepared" if fault == "journal" else "committed"):
                    raise OSError("disk full")
                return write(tx, value)

            monkeypatch.setattr(platform, "_journal", fail_log)
        if fault == "fence":
            job.expired = True
        success = fault in {"none", "timeout", "after_journal"}
        if success:
            assert platform.load_scene(candidate).scene_version == before + 1
            assert browser.receipt["status"] == "committed"
            if fault == "after_journal":
                assert job.events[-1]["component"] == "journal"
        else:
            with pytest.raises((ValueError, RuntimeError, OSError)):
                platform.load_scene(candidate)
            assert platform.scene.scene_version == before
        posted = int(prefix) + int(fault not in {"journal", "fence"})
        assert browser.calls.count(("POST", "/commitWorld")) == posted
        assert browser.calls.count(("GET", "/queryWorldCommit")) == int(fault in {"timeout", "unknown"})
    # Simulate sudden exit while a lease is still held, even for a verified commit.
    store.close()
    recovered = TaskStore(tmp_path / "db")
    try:
        existing, created = recovered.submit(request, enqueue=True)
        assert not created and existing["terminal"]
        result = existing["result"]
        assert result["recovery"]["state"] == "reconciling"
        assert not result["recovery"]["can_retry"]
        receipts = result.get("commitReceipts") or []
        assert len(receipts) == int(prefix) + int(success)
        assert len({r["transactionID"] for r in receipts}) == len(receipts)
        if success:
            assert receipts[-1]["transactionID"] == platform.last_transaction
        assert recovered.binding(sid)["uncertain"]
        assert not recovered.queued()
    finally:
        recovered.close()
        platform.client.close()


@pytest.mark.parametrize("en", [False, True], ids=["zh", "en"])
@pytest.mark.parametrize(
    "fault",
    [
        "playback",
        "playback_io",
        "playback_result",
        "trace",
        "conversation",
        "diagnostic",
        "publish",
        "after_publish",
        "lost_worker",
        "post_receipt_log",
    ],
)
def test_post_commit_fault_does_not_replace_success(tmp_path, monkeypatch, en, fault):
    async def scenario():
        service, browser = configured(tmp_path)
        sid = service.activate(SessionRequest(browserID="b"))["sessionID"]
        task = StartTask(
            sessionID=sid,
            browserID="b",
            clientRequestID="commit",
            scene=browser.world(),
            sceneDigest=digest(browser.world()),
            command="Move the apple 10 cm right" if en else "把苹果向右移动10厘米",
        )
        evidence = []

        def fail(*args, **kwargs):
            evidence.append(fault)
            if fault in {"playback_io", "diagnostic", "post_receipt_log"}:
                raise OSError("disk full")
            raise RuntimeError("Traceback: /tmp/private")

        if fault in {"playback", "playback_io"}:
            monkeypatch.setattr(service, "play", fail)
        if fault == "playback_result":

            def play(i, _):
                assert not service.tasks.update(i, "任务失败", {"outcome": "failed"}, uncertain=True)
                evidence.append(fault)

            monkeypatch.setattr(service, "play", play)
        if fault == "conversation":
            monkeypatch.setattr(service, "_record_conversation_turn", fail)
        if fault == "diagnostic":
            monkeypatch.setattr(service, "play", fail)
            from pathlib import Path

            saved = Path.mkdir

            def denied(path, *args, **kwargs):
                if path.name == "_diagnostics":
                    fail()
                return saved(path, *args, **kwargs)

            monkeypatch.setattr(Path, "mkdir", denied)
        if fault in {"publish", "after_publish"}:
            commit = service.tasks.update

            def publish(i, state, *args, **kwargs):
                if state != "任务完成" or evidence:
                    return commit(i, state, *args, **kwargs)
                if fault == "after_publish":
                    commit(i, state, *args, **kwargs)
                fail()

            monkeypatch.setattr(service.tasks, "update", publish)
        if fault == "lost_worker":
            execute = service.execute

            def die(i):
                execute(i)
                fail()

            monkeypatch.setattr(service, "execute", die)
        if fault == "post_receipt_log":
            from robot_agent_brain.web.gateway import GatewayScenePlatformAdapter

            journal = GatewayScenePlatformAdapter._journal

            def log(self, tx, value):
                if value["status"] == "committed":
                    fail()
                journal(self, tx, value)

            monkeypatch.setattr(GatewayScenePlatformAdapter, "_journal", log)

        row = service.admit(task)
        i = row["id"]
        if fault == "trace":
            from types import SimpleNamespace

            from robot_agent_brain.web import supervisor

            monkeypatch.setattr(supervisor, "interval", fail)
            service.perf_pending[i] = (SimpleNamespace(), 0.0)
        service.worker = asyncio.create_task(service.work())
        try:
            await asyncio.wait_for(service.queue.join(), 6)
            assert evidence, service.tasks.get(i)["result"]
            original = service.tasks.get(i)
            assert original["terminal"] and not service.tasks.busy()
            assert original["result"]["outcome"] == "scene_updated", original["result"]
            assert (
                original["result"]["commitReceipts"][-1]["transactionID"] == browser.receipt["transactionID"]
            )
            assert not original["result"]["recovery"]["can_retry"]
            assert "/tmp/private" not in json.dumps(original["result"])
            assert service.admit(task)["id"] == i
            assert browser.calls.count(("POST", "/commitWorld")) == 1
            assert not service.tasks.binding(sid)["uncertain"]
            assert not service.tasks.queued()
        finally:
            await service.supervisor.close()
            service.tasks.close()
            service.catalog_client.close()
            service.probe_client.close()

    asyncio.run(scenario())
