"""Real Brain HTTP + spawned workers + isolated JEV/27B, without any control port.

The simulated Gateway replays an archived matching scene and frame. OLS uses
read-only metadata snapshots. A loopback proxy can selectively fail model calls.
No browser, shared database, hardware, or production model service is used.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from integrated import CHAT, EMBED

from robot_agent_brain.web.protocol import digest
from robot_agent_brain.web.service import AgentService, create_http_app


async def main():
    import paths46

    paths46.CHAT = f"http://127.0.0.1:{CHAT}/v1"
    paths46.EMBED = f"http://127.0.0.1:{EMBED}/v1"
    from paths46 import ROOT, B, read, save
    from service46 import LocalCatalog, World, settings

    dest = ROOT / "http" / uuid4().hex
    dest.mkdir(parents=True)
    print(dest, flush=True)
    frozen = Path(os.environ["R1_SOURCE"]) / "var"
    pair = frozen / "fusion-v4/20261222-194805/sim_vision/07"
    screen = Path(read(pair / "input.json")["image"])
    world = World(read(screen.with_name("scene.json")))
    sim_rgb = screen.read_bytes()
    real_image = Path(
        read(frozen / "fusion-v45/20261227-024612/inputs/original.json")[0]["modes"]["real"]["image"]
    )
    real_rgb = real_image.read_bytes()
    settings_ = settings(dest)
    assert not settings_.execution_enabled
    library = LocalCatalog(settings_.asset_library_root)
    calls, results, blocked, http_errors = [], [], set(), []
    endpoints = {"chat": paths46.CHAT, "jev": paths46.EMBED}
    prepared = world.world()
    audit = {
        "scene": digest(prepared),
        "sim_frame": sha256(sim_rgb).hexdigest(),
        "sim_rgb": str(screen),
        "photo": sha256(real_rgb).hexdigest(),
        "real_rgb": str(real_image),
        "model": settings_.model,
        "execution_enabled": False,
        "endpoints": endpoints,
        "results": results,
        "errors": http_errors,
    }

    async with httpx.AsyncClient(trust_env=False, timeout=140) as upstream:

        async def relay(request):
            path = request.path
            payload = await request.read()
            if path.startswith(("/chat/v1/", "/jev/v1/")):
                name = path.split("/")[1]
                suffix = path.split("/v1/")[1]
                assert suffix in {"embeddings", "chat/completions", "models"}
                start = monotonic()
                packet = json.loads(payload) if payload else {}
                stage = packet.get("response_format", {}).get("json_schema", {}).get("name", suffix)
                log = {"provider": name, "stage": stage, "sha": sha256(payload).hexdigest()}
                if request.method == "POST":
                    calls.append(log)
                if name in blocked:
                    log.update(status=503, injected=True)
                    return web.json_response({"error": "Synthetic outage /tmp/private"}, status=503)
                reply = await upstream.request(
                    request.method,
                    endpoints[name] + "/" + suffix,
                    content=payload,
                    headers={"Content-Type": "application/json"},
                )
                log.update(status=reply.status_code, ms=round((monotonic() - start) * 1000, 2))
                return web.Response(
                    body=reply.content, status=reply.status_code, content_type="application/json"
                )
            if path in {"/list", "/scene", "/robot", "/model"}:
                assert request.method == "GET"
                key = (
                    (request.query["type"], None) if path == "/list" else (path[1:], int(request.query["id"]))
                )
                return web.json_response(library.responses[key])
            if path == "/captureScene":
                assert world.world() == prepared and request.query["id"] == "5"
                return web.json_response(
                    {
                        "browserID": "b",
                        "scene_id": world.scene.scene_id,
                        "scene_version": world.scene.scene_version,
                        "scene_sub_version": world.scene.scene_sub_version,
                        "sceneDigest": digest(prepared),
                        "playback_state": "stopped",
                        "image_base64": base64.b64encode(sim_rgb).decode(),
                        "width": 640,
                        "height": 480,
                        "image_encoding": "png",
                    }
                )
            if path not in {
                "/getWorld",
                "/brainCapabilities",
                "/acquireSceneLease",
                "/releaseSceneLease",
                "/commitWorld",
                "/queryWorldCommit",
            }:
                http_errors.append(path)
                return web.json_response({"error": "unexpected request"}, status=400)
            response = world.handle(
                httpx.Request(
                    request.method,
                    "http://127.0.0.1" + request.path_qs,
                    headers=request.headers,
                    content=payload,
                )
            )
            return web.Response(
                status=response.status_code, headers=dict(response.headers), body=response.content
            )

        mock = web.Application(client_max_size=32 * 1024 * 1024)
        mock.router.add_route("*", "/{tail:.*}", relay)
        async with TestServer(mock) as gateway:
            url = str(gateway.make_url("/")).rstrip("/")
            cfg = settings_.model_copy(
                update={"base_url": url + "/chat/v1", "fusion_router_url": url + "/jev/v1"}
            )
            audit["gateway"] = url
            audit["brain"] = []
            previous = {}

            async def test(part):
                nonlocal world
                svc = AgentService(
                    cfg, gateway_url=url, ols_url=url, joint_inventory=B / "catalog/joints.json"
                )
                assert not svc.config.execution_enabled and svc.supervisor.spec
                async with TestClient(TestServer(create_http_app(svc))) as client:
                    audit["brain"].append(str(client.make_url("/")))

                    async def post(path, data):
                        r = await client.post(path, json=data)
                        assert r.status == 200, (r.status, await r.text())
                        return await r.json()

                    async def session(mode, sid=None):
                        command = {"browserID": "b", "runtime_mode": mode}
                        if sid:
                            command.update(sessionID=sid)
                        info = await post("/sessions", command)
                        assert info["runtime_mode"] == mode
                        return info["sessionID"]

                    async def turn(mode, sid, cmd, *, outage="", label=""):
                        nonlocal previous
                        blocked.clear()
                        if outage:
                            blocked.add(outage)
                        begin = monotonic()
                        before = len(world.commit_spans)
                        marker = len(calls)
                        payload = {
                            "browserID": "b",
                            "runtime_mode": mode,
                            "command": cmd,
                            "sessionID": sid,
                            "clientRequestID": uuid4().hex,
                        }
                        if mode == "real":
                            payload.update(image_base64=base64.b64encode(real_rgb).decode(), camera_id=5)
                        else:
                            payload.update(scene=world.world(), sceneDigest=digest(world.world()))
                        entry = await post("/startTask", payload)
                        i = entry["taskID"]
                        assert (await post("/startTask", payload))["taskID"] == i
                        changes = []
                        async with asyncio.timeout(220):
                            while True:
                                response = await client.get(f"/queryTaskState?taskID={i}")
                                status = await response.json()
                                text = status.get("state_detail") or status["state"]
                                if not changes or text != changes[-1]:
                                    changes.append(text)
                                if status["terminal"]:
                                    break
                                await asyncio.sleep(0.12)
                        result = await (await client.get(f"/queryTaskResult?taskID={i}")).json()
                        assert "taskID" in result, result
                        assert (await post("/startTask", payload))["taskID"] == i
                        assert not result.get("executed") and not world.trajectories
                        assert "Traceback" not in str(result) and "/tmp/private" not in str(result)
                        diff = len(world.commit_spans) - before
                        assert diff <= 1
                        if mode != "sim_truth":
                            assert not diff and not result.get("dispatchable")
                        row = {
                            "mode": mode,
                            "text": cmd,
                            "outage": outage,
                            "label": label,
                            "task": i,
                            "calls": calls[marker:],
                            "states": changes,
                            "outcome": result["outcome"],
                            "reply": result["reply"],
                            "error": (result.get("error") or {}).get("code"),
                            "recovered": result.get("recovery"),
                            "commits": diff,
                            "stages": [r["stage"] for r in calls[marker:]],
                            "elapsed": round(monotonic() - begin, 3),
                            "sha": digest(world.world()),
                        }
                        results.append(row)
                        save(dest / f"{i}.json", result)
                        save(dest / "audit.json", audit)
                        print(
                            i,
                            label,
                            row["outcome"],
                            row["error"],
                            row["stages"],
                            diff,
                            row["reply"][:140],
                            flush=True,
                        )
                        blocked.clear()
                        previous = {"id": i, "payload": payload, "result": result}
                        return row

                    if part == 1:
                        sid = await session("sim_vision")
                        await turn("sim_vision", sid, "把苹果放进篮子里", label="sim-photo")
                        sid = await session("real")
                        await turn("real", sid, "Put the red apple in the white bowl.", label="real-photo")
                        await turn("real", sid, "任务进度", label="real-status")
                        await turn("real", sid, "取消", label="real-cancel")
                        sid = await session("sim_truth")
                        await turn("sim_truth", sid, "桌上有几个苹果？", label="healthy-router")
                        await turn("sim_truth", sid, "把苹果改成紫色", outage="jev", label="jev-outage")
                        await turn("sim_truth", sid, "把香蕉改成蓝色", outage="chat", label="chat-outage")
                        return sid
                    await session("sim_truth", previous["payload"]["sessionID"])
                    assert (await post("/startTask", previous["payload"]))["taskID"] == previous["id"]
                    check = await (await client.get(f"/queryTaskResult?taskID={previous['id']}")).json()
                    assert check == previous["result"]
                    sid = previous["payload"]["sessionID"]
                    await turn("sim_truth", sid, "查看进度", label="after-restart")
                    await turn("sim_truth", sid, "继续", label="resume")
                    await turn("sim_truth", sid, "What color is the banana?", label="new-question")
                    audit["health"] = (await (await client.get("/health")).json())["supervision"]

            await test(1)
            await test(2)
            assert not http_errors
            assert [r["outcome"] for r in results] == [
                "plan_ready",
                "plan_ready",
                "answered",
                "answered",
                "answered",
                "scene_updated",
                "failed",
                "answered",
                "scene_updated",
                "answered",
            ]
            assert [r["commits"] for r in results] == [0, 0, 0, 0, 0, 1, 0, 0, 1, 0]
            assert all(
                "embeddings" not in r["stages"] and "context_decomposition" not in r["stages"]
                for r in results[:4]
            )
            assert results[5]["stages"].count("embeddings") == 2 and "routes" in results[5]["stages"]
            assert results[6]["recovered"]["can_retry"] and len(results[6]["calls"]) == 2
            assert not results[7]["calls"] and results[7]["recovered"]["source_task"] == results[6]["task"]
            assert results[8]["recovered"]["source_task"] == results[6]["task"]
            assert "blue" in results[9]["reply"].lower()
            audit["finished"] = True
            save(dest / "audit.json", audit)


if __name__ == "__main__":
    asyncio.run(main())
