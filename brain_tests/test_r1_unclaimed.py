"""Claim and worker teardown fault boundaries in the HTTP parent."""

import asyncio
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_reliability_r1_modes import envelope, read, submit
from test_reliability_r1_supervision import create_session, wait_for
from test_web_service import configured

from robot_agent_brain.web import supervisor
from robot_agent_brain.web.service import create_http_app


@pytest.mark.parametrize("failure", ["claim_ack", "stop_worker"])
def test_interruption_between_durable_and_in_memory_state(
    tmp_path, monkeypatch, failure
):
    async def scenario():
        svc, world = configured(tmp_path)
        if failure == "claim_ack":
            claim = svc.tasks.claim

            def lost(key):
                monkeypatch.setattr(svc.tasks, "claim", claim)
                assert claim(key)
                raise sqlite3.OperationalError("failed to return after commit")

            monkeypatch.setattr(svc.tasks, "claim", lost)
        else:

            class LostSlot:
                def __init__(self, spec):
                    self.started = False

                def start(self, command):
                    self.started = True
                    raise BrokenPipeError

                def stop(self, *, graceful=False):
                    if self.started:
                        raise TimeoutError

            monkeypatch.setattr(supervisor, "ProcessSlot", LostSlot)
            svc.supervisor.spec = {"test": True}
        async with TestClient(TestServer(create_http_app(svc))) as client:
            sid = await create_session(client, "sim_truth")
            item = envelope(sid, "sim_truth", world, "a", "把苹果向右移动10厘米")
            i = await submit(client, item)
            await wait_for(lambda: svc.tasks.status(i)["terminal"])
            result = await read(client, i)
            assert result["outcome"] == "failed"
            assert not svc.tasks.claims() and not svc.tasks.busy()
            assert not world.receipt and (await submit(client, item)) == i
            if failure == "claim_ack":
                assert result["recovery"]["can_retry"]
                j = await submit(
                    client, dict(item, clientRequestID="b", command="继续")
                )
                await wait_for(lambda: svc.tasks.status(j)["terminal"])
                assert (await read(client, j))["outcome"] == "scene_updated"
                assert world.calls.count(("POST", "/commitWorld")) == 1
            else:
                assert result["recovery"]["state"] == "reconciling"
                assert svc.tasks.binding(sid)["uncertain"]
                assert not result["recovery"]["can_retry"]

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["real", "sim_truth", "sim_vision"])
@pytest.mark.parametrize("completed", [False, True])
def test_inactive_session_read_only_idempotency(tmp_path, monkeypatch, mode, completed):
    async def scenario():
        svc, world = configured(tmp_path)
        # Keep this row in the admission ledger, not in a live planner.
        monkeypatch.setattr(svc.supervisor, "offer", lambda _: None)
        async with TestClient(TestServer(create_http_app(svc))) as client:
            sid = await create_session(client, mode)
            item = envelope(sid, mode, world, "original", "Move the apple right")
            i = await submit(client, item)
            if completed:
                svc.tasks.update(
                    i, "任务完成", {"outcome": "answered", "reply": "done"}
                )
            second = await create_session(client, mode)
            assert not svc.tasks.binding(sid)["active"]
            assert await submit(client, item) == i
            for field, code in (
                ({"browserID": "another"}, "session_browser_not_active"),
                ({"clientRequestID": "new-key"}, "session_browser_not_active"),
                ({"command": "Delete it"}, "idempotency_conflict"),
            ):
                response = await client.post("/startTask", json=dict(item, **field))
                assert response.status == 409
                assert (await response.json())["error"]["code"] == code
            assert svc.tasks.binding(second)["active"]
            assert not svc.tasks.binding(sid)["active"]
            assert svc.tasks.db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
            assert not world.receipt

    asyncio.run(scenario())
