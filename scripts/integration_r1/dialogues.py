"""Loopback acceptance client. The only test double is the browser's live document.

Launch a separate Brain process with the test profile. The worker, ledger,
model calls, OLS readouts, gateway adapter and the HTTP API remain unmodified.
No trajectory, robot dispatch or image synthesis is offered by this fixture.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

import httpx
from aiohttp import web

from robot_agent_brain.web.gateway import durable_json
from robot_agent_brain.web.protocol import digest, validate_web_scene


class World:
    def __init__(self):
        self.reset(
            {
                "scene_schema_version": 1,
                "scene_id": 0,
                "scene_version": 1,
                "scene_name": "empty",
                "objects": [],
            }
        )

    def reset(self, scene):
        self.doc = scene
        self.lease = None
        self.commits = []
        self.allocator = max(
            (o["object_id_in_scene"] + 1 for o in scene["objects"]), default=0
        )
        self.calls = []

    async def respond(self, req):
        self.calls.append(req.path)
        js = web.json_response
        if req.path == "/brainCapabilities":
            return js(
                {
                    "browserID": "b",
                    "protocol": "brain-web/2",
                    "capabilities": [
                        "atomic_commit",
                        "sub_versioned_scene_identity",
                        "setup_only_local_edits",
                        "bound_browser",
                        "task_edit_lock",
                        "canonical_scene",
                        "agent_owned_phase",
                        "uncertain_recovery",
                    ],
                }
            )
        if req.path == "/acquireSceneLease":
            if self.lease:
                raise web.HTTPConflict()
            self.lease = uuid4().hex
            return js({"browserID": "b", "leaseToken": self.lease})
        if req.path == "/getWorld":
            return js(
                self.doc,
                headers={
                    "X-World-Source": "live",
                    "X-Browser-ID": "b",
                    "X-Playback-State": "stopped",
                    "X-Scene-Digest": digest(self.doc),
                    "X-Next-Object-ID": str(self.allocator),
                },
            )
        if req.path == "/releaseSceneLease":
            assert req.headers.get("X-Brain-Lease") == self.lease
            self.lease = None
            return js(
                {
                    "browserID": "b",
                    "state": "quarantined"
                    if (await req.json()).get("keepLocked")
                    else "released",
                }
            )
        if req.path == "/commitWorld":
            value = await req.json()
            assert self.lease and req.headers.get("X-Brain-Lease") == self.lease
            assert value["expected"] == {
                "scene_id": self.doc["scene_id"],
                "scene_version": self.doc["scene_version"],
                "scene_sub_version": self.doc.get("scene_sub_version", 0),
                "sceneDigest": digest(self.doc),
            }
            validate_web_scene(value["scene"])
            self.doc = value["scene"]
            self.allocator = max(
                self.allocator,
                max(
                    (o["object_id_in_scene"] + 1 for o in self.doc["objects"]),
                    default=0,
                ),
            )
            receipt = {
                "browserID": "b",
                "transactionID": value["transactionID"],
                "status": "committed",
                "scene_id": self.doc["scene_id"],
                "scene_version": self.doc["scene_version"],
                "scene_sub_version": self.doc.get("scene_sub_version", 0),
                "sceneDigest": digest(self.doc),
                "rejected_objects": [],
            }
            self.commits.append(receipt)
            return js(receipt)
        if req.path == "/queryWorldCommit":
            return js(self.commits[-1]) if self.commits else js({}, status=404)
        raise web.HTTPNotFound()


def load(f):
    return json.loads(Path(f).read_text())


class Run:
    def __init__(self, home, client, world):
        self.db = home / "brain/agent_tasks.sqlite3"
        self.world = world
        self.client = client
        self.home = home

    async def post(self, path, payload):
        r = await self.client.post(path, json=payload)
        if r.status_code != 200:
            raise RuntimeError(path, r.status_code, r.text[:330])
        return r.json()

    async def activate(self, sid=None, mode="sim_truth"):
        value = {"browserID": "b", "runtime_mode": mode}
        if sid:
            value["sessionID"] = sid
        self.sid = (await self.post("/sessions", value))["sessionID"]
        return self.sid

    async def turn(self, text, new=False):
        saved = self.world.doc
        previous = len(self.world.commits)
        idx = len(self.world.calls)
        payload = {
            "browserID": "b",
            "sessionID": self.sid,
            "command": text,
            "clientRequestID": uuid4().hex,
            "scene": saved,
            "sceneDigest": digest(saved),
            "scene_sub_version": saved.get("scene_sub_version", 0),
            "new_task": new,
        }
        started = time.monotonic()
        accepted = await self.post("/startTask", payload)
        key = accepted["taskID"]
        while True:
            r = await self.client.get("/queryTaskResult", params={"taskID": key})
            if r.status_code == 200:
                break
            if r.status_code != 202 or time.monotonic() - started > 240:
                raise RuntimeError("poll", key, r.status_code, r.text[:300])
            await asyncio.sleep(0.1)
        took = round((time.monotonic() - started) * 1000, 1)
        assert (await self.post("/startTask", payload))["taskID"] == key
        with sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True) as db:
            raw, terminal = db.execute(
                "select result,terminal from tasks where id=?", (key,)
            ).fetchone()
        assert terminal
        result = json.loads(raw)
        public = r.json()
        trace = self.home / "brain" / self.sid / "semantic" / f"{key}.json"
        route = (
            load(trace)["trace"]
            if trace.exists()
            else result.get("metrics", {}).get("semantic_profile", {"lane": "full"})
        )
        status = result["outcome"]
        commits = len(self.world.commits) - previous
        assert not result.get("executed")
        if commits:
            assert result["sceneDigest"] == digest(self.world.doc)
            assert result["commitReceipts"] == self.world.commits[previous:]
        print(
            key,
            text,
            route["lane"],
            route.get("reason", ""),
            status,
            str(public.get("reply"))[:98],
            (result.get("error") or {}).get("code"),
            took,
            flush=True,
        )
        return {
            "text": text,
            "session": self.sid,
            "request": payload["clientRequestID"],
            "task_id": key,
            "fresh": True,
            "ms": took,
            "before": saved,
            "after": self.world.doc,
            "commits": commits,
            "result": result,
            "public_reply": public.get("reply"),
            "model_calls": result.get("metrics", {}).get("model_calls"),
            "new_task": new,
            "dup_ok": True,
            "aborted": False,
            "route": route,
            "staged_writes": self.world.calls[idx:].count("/commitWorld"),
            "payload": payload,
            "platform_calls": self.world.calls[idx:],
        }


async def main(opts):
    world = World()
    app = web.Application(client_max_size=64 * 1024**2)
    app.router.add_route("*", "/{path:.*}", world.respond)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", opts.gateway_port).start()
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{opts.brain_port}", trust_env=False, timeout=70
        ) as http:
            r = Run(opts.home.resolve(), http, world)
            for name in opts.ids:
                if name == "smoke":
                    await r.activate()
                    rows = [
                        await r.turn(t)
                        for t in (
                            "请在桌上增加一个苹果吧",
                            "把它改成绿色",
                            "把苹果移到桌面右侧",
                            "请问桌上有什么？",
                            "抓起苹果",
                        )
                    ]
                    durable_json(opts.home / "smoke" / (r.sid + ".json"), rows)
                    continue
                original = load(
                    opts.baseline / "raw/verified/full/1/v49/records" / (name + ".json")
                )["record"]
                world.reset(original["turns"][0]["before"])
                await r.activate()
                packet = {
                    "session": r.sid,
                    "turns": [],
                    "restarted": False,
                    "extra": None,
                }
                for turn in original["turns"]:
                    packet["turns"].append(await r.turn(turn["text"], turn["new_task"]))
                durable_json(opts.home / opts.tag / (name + ".json"), packet)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("home", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--brain-port", type=int, default=18654)
    parser.add_argument("--gateway-port", type=int, default=18653)
    parser.add_argument("--tag", default="dev")
    parser.add_argument("ids", nargs="+")
    asyncio.run(main(parser.parse_args()))
