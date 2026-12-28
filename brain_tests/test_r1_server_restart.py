"""Cut the HTTP parent and its open sockets mid-request, then reopen the same store.

These tests start disposable loopback processes. The fake browser and model
are owned by the test, outside the parent being killed. No outbound calls.
"""

import asyncio
import json
import multiprocessing
from contextlib import asynccontextmanager

import httpx
import pytest

pytest.importorskip("aiohttp")
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_reliability_r1_modes import envelope
from test_v4_planner import detected, plan, skill
from test_web_gateway import Browser

from robot_agent_brain.config import BrainConfig
from robot_agent_brain.web.protocol import digest
from robot_agent_brain.web.service import AgentService, create_http_app

MOVE = "把苹果向右移动10厘米"


def serve_disposable(root, endpoint, conn):
    async def serve():
        config = BrainConfig(
            provider="qwen",
            planner="recipe",
            model="local-test",
            base_url=endpoint + "/v1",
            understanding_wire_format="full",
            scene_id_bits=32,
            scene_platform_object_ids={0},
            output_dir=str(root),
            reliability={"workers": 1, "shutdown_grace": 1},
        )
        assert not config.execution_enabled
        service = AgentService(config, gateway_url=endpoint, ols_url=endpoint)
        async with TestServer(create_http_app(service)) as http:
            conn.send(str(http.make_url("/")))
            while not conn.poll():
                await asyncio.sleep(0.05)

    asyncio.run(serve())


@asynccontextmanager
async def brain(root, endpoint):
    ctx = multiprocessing.get_context("spawn")
    pipe, child = ctx.Pipe()
    proc = ctx.Process(target=serve_disposable, args=(root, endpoint, child))
    proc.start()
    child.close()
    try:
        assert await asyncio.to_thread(pipe.poll, 15)
        async with httpx.AsyncClient(base_url=pipe.recv(), trust_env=False, timeout=15) as client:
            yield proc, client
    finally:
        if proc.is_alive():
            pipe.send(None)
            await asyncio.to_thread(proc.join, 8)
        if proc.is_alive():
            proc.kill()
        await asyncio.to_thread(proc.join, 5)
        pipe.close()
        assert not proc.is_alive()
        proc.close()


async def result(client, key):
    async with asyncio.timeout(20):
        while True:
            response = await client.get("/queryTaskResult", params={"taskID": key})
            if response.status_code != 202:
                assert response.status_code == 200, response.text
                return response.json()
            await asyncio.sleep(0.035)


async def post(client, path, data):
    reply = await client.post(path, json=data)
    assert reply.status_code == 200, reply.text
    return reply.json()


def decision(stage):
    if stage == "task_decomposition":
        return {"steps": [{"kind": "scene_edit", "instruction": MOVE}]}
    if stage == "task_understanding":
        return {
            "protocol_version": "task_understanding.v3.1",
            "status": "accepted",
            "turn_kind": "scene_edit",
            "scene_edit": {
                "entities": [{"entity_id": "old", "semantic_name": "apple", "category": "fruit"}],
                "operations": [
                    {"operation": "translate", "target": "old", "direction": "right", "distance_m": 0.1}
                ],
            },
        }
    if stage == "observation_v8":
        return detected()
    assert stage == "task_skills", stage
    return plan(skill("PickAndPlace", target=3, relation="inside"))


@pytest.mark.parametrize("crash", ["commit_ack", "reading_model", "queued_other_session"])
def test_parent_process_abrupt_exit_never_replays_an_effect(tmp_path, crash):
    async def scenario():
        world = Browser()
        received, release = asyncio.Event(), asyncio.Event()
        traces, verified = [], []

        async def relay(request):
            raw = await request.read()
            if request.path == "/v1/chat/completions":
                response_schema = json.loads(raw)["response_format"]["json_schema"]
                stage = response_schema["name"]
                traces.append(stage)
                value = decision(stage)
                fields = response_schema["schema"].get("properties", {})
                if "user_turn" in fields:
                    value = {"user_turn": fields["user_turn"]["const"], "decision": value}
                if len(traces) == 1 and crash != "commit_ack":
                    received.set()
                    await asyncio.wait_for(release.wait(), 25)
                return web.json_response(
                    {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]}
                )
            if request.path == "/resolveUncertain":
                body = json.loads(raw)
                assert body["expected_digest"] == digest(world.world())
                assert body["transactionID"] == world.receipt["transactionID"]
                verified.append(body)
                return web.json_response(
                    {
                        "state": "resolved",
                        "resolutionID": "recovery-one",
                        "taskID": body["taskID"],
                        "transactionID": body["transactionID"],
                        "browserID": "b",
                        "sessionID": body["sessionID"],
                        "scene_id": world.scene.scene_id,
                        "scene_version": world.scene.scene_version,
                        "scene_sub_version": world.scene.scene_sub_version,
                        "sceneDigest": body["expected_digest"],
                    }
                )
            response = world.handle(
                httpx.Request(
                    request.method, "http://127.0.0.1" + request.path_qs, headers=request.headers, content=raw
                )
            )
            if request.path == "/commitWorld":
                assert crash == "commit_ack" and world.receipt
                received.set()
                await asyncio.wait_for(release.wait(), 25)
            return web.Response(
                status=response.status_code, headers=dict(response.headers), body=response.content
            )

        server = web.Application()
        server.router.add_route("*", "/{rest:.*}", relay)
        async with TestServer(server) as gateway:
            endpoint = str(gateway.make_url("/")).rstrip("/")
            try:
                async with brain(tmp_path, endpoint) as (proc, client):
                    mode = "sim_truth" if crash == "commit_ack" else "real"
                    session = (await post(client, "/sessions", {"browserID": "b", "runtime_mode": mode}))[
                        "sessionID"
                    ]
                    item = envelope(
                        session,
                        mode,
                        world,
                        "first",
                        MOVE if mode == "sim_truth" else "Put the first tool into the tray.",
                    )
                    first = (await post(client, "/startTask", item))["taskID"]
                    async with asyncio.timeout(15):
                        while not received.is_set():
                            state = (await client.get("/queryTaskState", params={"taskID": first})).json()
                            if state["terminal"]:
                                pytest.fail(str((traces, world.calls, await result(client, first)))[:1200])
                            await asyncio.sleep(0.04)
                    assert (await post(client, "/startTask", item))["taskID"] == first
                    if crash == "queued_other_session":
                        other = (await post(client, "/sessions", {"browserID": "b", "runtime_mode": "real"}))[
                            "sessionID"
                        ]
                        second_item = {**item, "sessionID": other}
                        second = (await post(client, "/startTask", second_item))["taskID"]
                        assert second != first
                        assert (
                            await client.get("/queryTaskResult", params={"taskID": second})
                        ).status_code == 202
                    proc.kill()
                    await asyncio.to_thread(proc.join, 5)
                    assert not proc.is_alive()
            finally:
                release.set()
            async with brain(tmp_path, endpoint) as (_, client):
                failed = await result(client, first)
                assert failed["outcome"] == "failed" and failed["error"]["code"] == "service_restarted"
                ticket = failed["recovery"]
                if crash == "commit_ack":
                    assert ticket["state"] == "reconciling" and not ticket["can_retry"]
                    assert (await post(client, "/startTask", item))["taskID"] == first
                    assert (
                        await client.post("/startTask", json={**item, "clientRequestID": "another"})
                    ).status_code == 409
                    proof = await post(client, "/resolveUncertain", {"sessionID": session, "browserID": "b"})
                    assert proof["state"] == "resolved", proof
                    assert len(verified) == 1
                    assert world.calls.count(("POST", "/commitWorld")) == 1
                    assert world.calls.count(("GET", "/queryWorldCommit")) == 1
                    assert world.scene.scene_version == 1 and not world.trajectories
                    assert (await post(client, "/startTask", item))["taskID"] == first
                    assert traces == ["task_decomposition", "task_understanding"]
                else:
                    assert ticket["can_retry"] and not world.calls
                    if crash == "reading_model":
                        assert (await post(client, "/startTask", item))["taskID"] == first
                        second_item = {**item, "command": "continue", "clientRequestID": "resume"}
                        second = (await post(client, "/startTask", second_item))["taskID"]
                    ready = await result(client, second)
                    assert ready["outcome"] == "plan_ready" and not ready["executed"]
                    assert (await post(client, "/startTask", second_item))["taskID"] == second
                    assert traces == ["observation_v8", "observation_v8", "task_skills"]
                assert await result(client, first) == failed

    asyncio.run(scenario())
