"""Replay historical Task requests using their recorded RGB and scene metadata.

The historical MuJoCo images and reconstructed OLS geometry are fixtures.
Visibility is scored independently of any matching of simulated projections.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import itertools
from pathlib import Path

import httpx
from aiohttp import web
from dialogues import Run, World, digest, durable_json, load


class Archive(World):
    def select(self, frame: Path, doc):
        self.reset(doc)
        self.header = load(frame / "frame.json")
        raw = (frame / "observation.png").read_bytes()
        assert hashlib.sha256(raw).hexdigest() == self.header["image_sha"]
        assert self.header["sceneDigest"] == digest(doc)
        self.rgb = base64.b64encode(raw).decode("ascii")

    async def respond(self, req):
        if req.path not in {"/captureScene", "/get2DAABB"}:
            return await super().respond(req)
        self.calls.append(req.path)
        if not self.lease or req.headers.get("X-Brain-Lease") != self.lease:
            raise web.HTTPConflict(reason="RGB requires ownership")
        if digest(self.doc) != self.header["sceneDigest"]:
            raise web.HTTPConflict(reason="RGB no longer matches")
        payload = {
            k: self.header[k]
            for k in (
                "scene_id",
                "scene_version",
                "scene_sub_version",
                "sceneDigest",
                "camera_id",
                "width",
                "height",
            )
        }
        payload.update(browserID="b", playback_state="stopped")
        if req.path == "/captureScene":
            payload.update(image_base64=self.rgb, image_encoding="png")
        else:
            payload.update(
                self.header["instances"].get(req.query["id"], {"visible": False})
            )
        return web.json_response(payload)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("history", type=Path)
    ap.add_argument("home", type=Path)
    ap.add_argument("name")
    ap.add_argument("--include", nargs="*")
    ap.add_argument("--check-continuation", action="store_true")
    ap.add_argument("--gateway", type=int, default=18655)
    ap.add_argument("--brain", type=int, default=18656)
    opts = ap.parse_args()
    home = opts.home.resolve()
    out = home / opts.name
    out.mkdir(parents=True, exist_ok=True)
    commands = load(opts.history / "inputs.json")
    samples = load(opts.history / "dialogues.json")
    world = Archive()
    app = web.Application(client_max_size=64 * 1024**2)
    app.router.add_route("*", "/{path:.*}", world.respond)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", opts.gateway).start()
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{opts.brain}", trust_env=False, timeout=75
        ) as http:
            run = Run(home, http, world)
            stats = []
            for (mode, case), group in itertools.groupby(
                samples, key=lambda x: (x["mode"], x["case"])
            ):
                dst = out / f"{mode}_{case}.json"
                if opts.include and case not in opts.include:
                    continue
                if dst.exists():
                    stats.extend(load(dst)["rows"])
                    continue
                print(mode, case, flush=True)
                fixture = opts.history / "raw/camera/frames" / commands[case]["frame"]
                world.select(
                    fixture, load(opts.history / mode / case / "turn-1.json")["before"]
                )
                await run.activate(mode=mode)
                rows = []
                evidence = []
                for expected in group:
                    turn = await run.turn(expected["user"])
                    result = turn["result"]
                    assert mode == "sim_truth" or (
                        not turn["commits"]
                        and "/get2DAABB" not in turn["platform_calls"]
                    )
                    assert world.lease is None
                    reply = turn["public_reply"] or ""
                    rows.append(
                        {
                            "mode": mode,
                            "case": case,
                            "turn": expected["turn"],
                            "user": expected["user"],
                            "old": expected["outcome"],
                            "old_error": expected["error"],
                            "old_reply": expected["reply"],
                            "outcome": result["outcome"],
                            "reply": reply,
                            "error": (result.get("error") or {}).get("code"),
                            "preview": result.get("delivery_status"),
                            "lane": turn["route"]["lane"],
                            "usable": bool(reply.strip())
                            and all(
                                term not in reply
                                for term in (
                                    "BrainError",
                                    "atomic_",
                                    "context_",
                                    "KeyError",
                                    "Traceback",
                                    "ValueError",
                                    "QwenProviderError",
                                )
                            ),
                        }
                    )
                    evidence.append(turn)
                if opts.check_continuation and mode == "sim_truth" and case == "E103":
                    follow = []
                    for user in ("取消", "桌上有几个水瓶？"):
                        turn = await run.turn(user)
                        assert (
                            not turn["commits"]
                            and turn["public_reply"]
                            and world.lease is None
                        )
                        follow.append(turn)
                    durable_json(out / "recovery.json", follow)
                durable_json(dst, {"rows": rows, "evidence": evidence})
                stats.extend(rows)
                durable_json(out / "summary.json", stats)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
