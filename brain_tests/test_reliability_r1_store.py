"""40 restart/replay cases covering preview, quick and live-scene boundaries."""

import json
from functools import partial

import pytest

from robot_agent_brain.reliability import (
    Attempt,
    AttemptExpired,
    ReliabilityConfig,
    supervising,
)
from robot_agent_brain.web.protocol import PhotoTask, StartTask, digest
from robot_agent_brain.web.recovery import ticket
from robot_agent_brain.web.task_store import TaskStore


def payload(session, mode="sim_truth", key="key", text="Take the bottle", *, scene=None, preset=False):
    data = {"sessionID": session, "browserID": "user", "clientRequestID": key, "command": text}
    if mode == "real":
        return PhotoTask(**data, image_base64="eA==", camera_id=2)
    if preset:
        data.update(command="", quickCommandIds=["one"])
    scene = scene or {"scene_id": 0, "objects": []}
    return StartTask(**data, scene=scene, sceneDigest=digest(scene))


def claimed(store, task):
    row, fresh = store.submit(task, turn_locale=True, enqueue=True)
    assert fresh
    i = row["id"]
    owner = store.claim(i)
    assert owner and not store.claim(i)
    return Attempt(ReliabilityConfig(), i, owner, partial(store.advance, i, owner))


@pytest.mark.parametrize("profile", ["sim_truth", "real", "sim_vision", "quick_vision"])
@pytest.mark.parametrize(
    "phase",
    [
        "queued",
        "starting",
        "planning",
        "lease",
        "write",
        "committed",
        "dispatch",
        "released",
        "draft",
        "terminal",
    ],
)
def test_reopen_after_exit_has_one_authoritative_result(tmp_path, profile, phase):
    db = tmp_path / "recovery.sqlite3"
    store = TaskStore(db)
    preset = profile == "quick_vision"
    mode = "sim_vision" if preset else profile
    can_write = preset or mode == "sim_truth"
    sid = store.activate("user", runtime_mode=mode)
    task = payload(sid, mode, preset=preset)
    row, fresh = store.submit(task, turn_locale=True, enqueue=True)
    i = row["id"]
    assert fresh and row["phase"] == "queued"
    assert not store.submit(task, enqueue=True)[1]
    changed = task.model_copy(update={"clientRequestID": "other"})
    with pytest.raises(ValueError, match="task_busy"):
        store.submit(changed)
    assert store.overdue(-1) == [i]
    successful = {
        "outcome": "scene_updated" if can_write else "plan_ready",
        "executed": False,
        "reply": "Ready.",
        "metrics": {},
    }
    receipt = {"status": "committed", "transactionID": "tx", "sceneDigest": "a" * 64}
    if phase != "queued":
        owner = store.claim(i)
        job = Attempt(ReliabilityConfig(), i, owner, partial(store.advance, i, owner))
        assert not store.interrupt(i, "late_queue_expiration")
        with supervising(job):
            if phase != "starting":
                job.advance("planning")
            if can_write and phase in {
                "lease",
                "write",
                "committed",
                "released",
                "draft",
                "terminal",
                "dispatch",
            }:
                job.advance("lease", effect="lease")
                if phase == "dispatch":
                    job.advance("dispatch", effect="dispatch", control_request="command-1")
                elif phase != "lease":
                    job.advance("commit", effect="write", transaction="tx")
                    if phase != "write":
                        job.advance("saving", effect="committed", receipt=receipt)
                        successful.update(commitReceipts=[receipt])
                        if phase != "committed":
                            job.advance("saving", effect="released")
            elif not can_write and phase not in {"starting", "planning"}:
                job.advance(
                    {
                        "lease": "vision",
                        "write": "model",
                        "committed": "saving",
                        "released": "retry",
                        "dispatch": "fallback",
                    }.get(phase, "vision")
                )
            if phase in {"draft", "terminal"}:
                store.stage_result(i, successful)
                if phase == "terminal":
                    store.update(i, "任务完成", successful)
    store.close()
    store = TaskStore(db)
    try:
        r, fresh = store.submit(task, enqueue=True)
        assert not fresh and r["id"] == i
        expected_block = can_write and phase in {"lease", "write", "committed", "dispatch"}
        assert bool(store.binding(sid)["uncertain"]) == expected_block
        if phase == "queued":
            assert not r["terminal"] and store.queued() == [i]
            owner = store.claim(i)
            assert store.update(i, "任务完成", successful, owner=owner)
        else:
            assert r["terminal"] and not store.busy()
            if phase in {"draft", "terminal"}:
                assert r["result"]["outcome"] == successful["outcome"]
                assert r["result"].get("commitReceipts") == successful.get("commitReceipts")
                assert ("memory_warning" in r["result"]["metrics"]) == (phase == "draft")
            else:
                result = r["result"]
                assert result["error"]["code"] == "service_restarted"
                assert result["recovery"]["can_retry"] == (
                    not expected_block and not preset and r["boundary"] == "clean"
                )
                assert bool(ticket(store, sid, i + 1)) == result["recovery"]["can_retry"]
                if expected_block:
                    with pytest.raises(ValueError, match="session_reconciliation_required"):
                        store.submit(changed)
                    if phase in {"committed", "write"}:
                        assert result["recovery_context"]["transactionID"] == "tx"
                    if phase == "dispatch":
                        assert result["execution"]["request_id"] == "command-1"
                if can_write and phase in {"released", "committed"}:
                    assert result["commitReceipts"] == [receipt]
                    assert not result["recovery"]["can_retry"]
        # A late worker, a failed background logger and another restart cannot overwrite the winner.
        final = store.get(i)
        assert not store.interrupt(i, "worker_timeout", owner=owner)
        assert not store.update(i, "任务失败", {"outcome": "failed"}, owner=owner)
        with pytest.raises(AttemptExpired):
            store.advance(i, owner, "commit", effect="write")
        assert not store.update(i, "任务失败", {"outcome": "failed"}, uncertain=True)
        assert store.get(i) == final
        with pytest.raises(ValueError, match="idempotency_conflict"):
            store.submit(task.model_copy(update={"command": "different"}))
        assert store.db.execute("select count(*) from tasks").fetchone()[0] == 1
        store.close()
        store = TaskStore(db)
        assert json.dumps(store.get(i), sort_keys=True) == json.dumps(final, sort_keys=True)
    finally:
        store.close()
