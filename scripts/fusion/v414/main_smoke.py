"""Exercise installed R1 endpoints with a disposable gateway, OLS and CPU workers."""

import asyncio
import base64
import json
import secrets
import shutil
import sys
import time
from contextlib import AsyncExitStack
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import httpx
from aiohttp import web
from PIL import Image

from robot_agent_brain.web.protocol import digest
from scripts.fusion.v412.replay_dialogue import (
    ROOT,
    URL,
    World,
    durable_json,
    host,
    launch,
    load,
)

base = ROOT / "var/integration-r1/20261228-0047"
home = Path(sys.argv[1]).resolve()
home.mkdir(parents=True, exist_ok=False)
private = "--private" in sys.argv
port = 18951 if private else 18941
secret = secrets.token_hex(32)
control = secrets.token_hex(32)
world = World()
ols = base / "stack/ols-live"
scene = ols / "data/scenes/3/ur5_table_sorting.json"
world.reset(load(scene))
calls = []
live = "--live" in sys.argv
sim_rgb = (
    base
    / "tests/ui-release/accept/brain/e20b36e80367486ebb1fb0f9838e95b9/preview-d54a4ec05ec2447e8fe44f0135331e4f/rgb.png"
)
photo = (
    Path(
        load(ROOT / "var/fusion-v413/20261228-205722/refresh/14/0/result.json")["image"]
    )
    if live
    else scene.with_suffix(".jpg")
)


async def camera(req):
    if req.path != "/captureScene":
        return await world.respond(req)
    world.calls.append(req.path)
    assert world.lease
    stream = BytesIO()
    Image.new("RGB", (640, 480), "white").save(stream, "PNG")
    return web.json_response(
        {
            "width": 640,
            "height": 480,
            "image_encoding": "png",
            "image_base64": base64.b64encode(
                sim_rgb.read_bytes() if live else stream.getvalue()
            ).decode(),
            "browserID": "b",
            "scene_id": world.doc["scene_id"],
            "scene_version": world.doc["scene_version"],
            "sceneDigest": digest(world.doc),
            "playback_state": "stopped",
        }
    )


async def model(req):
    payload = await req.json()
    stage = payload["response_format"]["json_schema"]["name"]
    calls.append(stage)
    print(stage, flush=True)
    if live:
        async with httpx.AsyncClient(
            base_url="http://127.0.0.1:18667", trust_env=False, timeout=100
        ) as local:
            for _ in range(45):
                if not any(
                    s["is_processing"] for s in (await local.get("/slots")).json()
                ):
                    break
                await asyncio.sleep(1)
            else:
                raise RuntimeError("shared model busy")
            result = await local.post(req.path, json=payload)
            return web.Response(
                body=result.content,
                status=result.status_code,
                content_type="application/json",
            )
    if stage == "inventory":
        response = {
            "objects": [
                {
                    "ref": 1,
                    "kind": "apple",
                    "label": "苹果",
                    "bbox_2d": [100, 100, 200, 200],
                },
                {
                    "ref": 2,
                    "kind": "basket",
                    "label": "篮子",
                    "bbox_2d": [300, 300, 750, 850],
                },
            ]
        }
    elif stage == "task_skills":
        response = {
            "status": "ready",
            "skills": [
                {
                    "step": 1,
                    "arm": "arm1",
                    "skill": "PickUp",
                    "item": {"name": "苹果", "entity_id": 1, "selection": "unique"},
                }
            ],
        }
    else:
        raise ValueError(stage)
    return web.json_response(
        {
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(response)}}
            ]
        }
    )


async def check(client, mode, prior=None):
    async def post(url, body):
        r = await client.post(url, json=body)
        assert r.status_code == 200, (r.status_code, r.text[:500])
        return r.json()

    sid = (
        await post(
            "/sessions",
            dict(
                browserID="b",
                runtime_mode=mode,
                **({"sessionID": prior[0]} if prior else {}),
            ),
        )
    )["sessionID"]
    caps = (await client.get("/brainCapabilities", params={"sessionID": sid})).json()
    assert caps["graph_first"] and caps["world_api"] == private
    durable_json(home / (mode + ".caps.json"), caps)
    wid = prior[1] if prior else None
    for stage in ["restart"] if prior else ["first", "next", "graph-only"]:
        payload = {
            "sessionID": sid,
            "browserID": "b",
            "command": "拿起易拉罐" if live and mode == "real" else "拿起苹果",
            "clientRequestID": uuid4().hex,
            "new_task": True,
        }
        only = stage == "graph-only"
        if only:
            payload.update(graph_only=True)
        if mode == "sim_vision":
            payload.update(
                scene=world.doc, sceneDigest=digest(world.doc), scene_sub_version=0
            )
        elif not only:
            payload.update(
                image_base64=base64.b64encode(photo.read_bytes()).decode(), camera_id=5
            )
        index = len(calls)
        key = (await post("/startTask", payload))["taskID"]
        start = time.monotonic()
        while time.monotonic() - start < 100:
            resp = await client.get("/queryTaskResult", params={"taskID": key})
            if resp.status_code != 202:
                break
            await asyncio.sleep(0.1)
        result = resp.json()
        durable_json(home / (mode + "-" + stage + ".json"), result)
        print(
            mode,
            stage,
            resp.status_code,
            result.get("outcome"),
            result.get("error"),
            result.get("perception"),
            flush=True,
        )
        assert (
            result["outcome"] == "plan_ready"
            and not result["executed"]
            and not result["dispatchable"]
        ), str(result)[:400]
        receipt = await client.get(f"/tasks/{key}/artifacts/handoff")
        job = receipt.json()
        preview = (await client.get(f"/tasks/{key}/artifacts/preview")).json()
        assert preview["commands"] == job["commands"] and preview["catalog"]
        eid = job["commands"][0]["parameters"]["entity_id"]
        if live and eid is None:
            role = job["commands"][0]["parameters"]
            assert (
                role["needs_localization"]
                and role["target_semantics"]["name"] in payload["command"]
            )
        else:
            assert eid if live else eid == 1
        if stage == "first":
            first_id = eid
        elif not prior:
            assert first_id == eid
        if wid:
            assert wid == job["world_id"]
        wid = job["world_id"]
        assert (await post("/startTask", payload))["taskID"] == key
        if private:
            head = {
                "Authorization": "Bearer " + (control if mode == "real" else secret)
            }
            url = "/worlds/" + wid
            snapshot = (await client.get(url, headers=head)).json()
            if stage == "first":
                event = {
                    "robot_id": "robot",
                    "source": "control" if mode == "real" else "brain",
                    "event_type": "hands_confirmed",
                    "event_id": "empty",
                    "base_revision": snapshot["world_revision"],
                    "changes": {"hands": {"arm1": None}},
                }
                assert (
                    await client.post(url + "/events", json=event, headers=head)
                ).status_code == 200
                assert (
                    await client.post(
                        url + "/placement", json={"robot_id": "robot"}, headers=head
                    )
                ).status_code == 409
                if mode == "real":
                    assert (
                        await client.get("/brainCapabilities", headers=head)
                    ).status_code == 401
                else:
                    assert (
                        await client.get(
                            url, headers={"Authorization": "Bearer " + control}
                        )
                    ).status_code == 403
            else:
                assert result["light_task"] and calls[index:] == [], calls[index:]
        else:
            assert calls[index:] == (
                ["inventory", "task_skills"] if stage == "first" else ["task_skills"]
            )
        if not private:
            assert (await client.get("/worlds/" + wid)).status_code == 404
    return sid, wid


async def main():
    async with AsyncExitStack() as stack:
        await host(camera, port + 1, stack)
        await host(model, port + 3, stack)
        data = home / "ols"
        data.mkdir()
        for f in (ols / "data").iterdir():
            if f.is_dir():
                (data / f.name).symlink_to(f)
            elif f.is_file():
                shutil.copyfile(f, data / f.name)
        await launch(
            stack,
            home,
            "ols",
            [
                sys.executable,
                "-u",
                "server.py",
                "--host",
                "127.0.0.1",
                "--port",
                str(port + 2),
                "--data-dir",
                str(data),
            ],
            ols,
        )
        cfg = load(base / "live/preview.json")
        assert not cfg["execution_enabled"] and cfg["semantic_bundle"]
        cfg.update(
            base_url=URL + str(port + 3) + "/v1",
            output_dir=str(home / "brain"),
            fusion_evidence_dir=str(home / "traces"),
            execution_workspace_root=str(home / "requests"),
        )
        if private:
            keyfile = home / "world.json"
            keyfile.touch(mode=0o600)
            keyfile.write_text(
                json.dumps(
                    {
                        "world_id": "authorized",
                        "database": "world.sqlite3",
                        "robot_id": "robot",
                        "brain_token": secret,
                        "controllers": [{"token": control, "robot_id": "robot"}],
                    }
                )
            )
            stack.callback(keyfile.unlink)
            cfg["world_config"] = str(keyfile)
        durable_json(home / "profile.json", cfg)
        previous = {}
        for phase in range(1 if live else 2):
            async with AsyncExitStack() as child:
                await launch(
                    child,
                    home,
                    "server" + str(phase),
                    [
                        sys.executable,
                        "-u",
                        "-m",
                        "robot_agent_brain",
                        "serve",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--gateway-url",
                        URL + str(port + 1),
                        "--ols-url",
                        URL + str(port + 2),
                        "--config",
                        str(home / "profile.json"),
                        "--joint-inventory",
                        str(base / "live/catalog/joints.json"),
                    ],
                )
                client = await child.enter_async_context(
                    httpx.AsyncClient(
                        base_url=URL + str(port), trust_env=False, timeout=60
                    )
                )
                if private:
                    client.headers["Authorization"] = "Bearer " + secret
                for _ in range(120):
                    try:
                        if (await client.get("/brainCapabilities")).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.25)
                for mode in ("real", "sim_vision"):
                    previous[mode] = await check(client, mode, previous.get(mode))
        assert (
            world.calls.count("/captureScene") == 1
            and not world.commits
            and not world.lease
        )
        durable_json(
            home / "verified.json",
            {"sessions": previous, "model": calls, "gateway": world.calls},
        )


asyncio.run(main())
