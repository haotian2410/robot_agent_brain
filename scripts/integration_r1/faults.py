"""Inject transport faults through loopback HTTP; no in-process provider replacements.

Uses an isolated SQLite database, disabled robot dispatch and a disposable World.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from aiohttp import web
from dialogues import Run, World, durable_json, load

BRAIN, DOC, MODEL = 18661, 18662, 18663
LOCAL = "http://127.0.0.1:"


class FaultProxy:
    def __init__(self, upstream):
        self.upstream = upstream
        self.calls = []
        self.fault = None

    async def respond(self, req):
        embedding = req.path.endswith("/embeddings")
        payload = await req.read()
        role = "jev" if embedding else "planner"
        fault = self.fault
        self.calls.append({"component": role, "path": req.path, "fault": fault})
        if not embedding and fault == "delay":
            await asyncio.sleep(5)
            return web.json_response({"error": "late"}, status=503)
        if not embedding and fault == "malformed":
            return web.json_response(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "broken JSON <PRIVATE_DIAGNOSTIC>"},
                        }
                    ]
                }
            )
        if not embedding and fault == "bad_envelope":
            return web.json_response({"unexpected": "<PRIVATE_DIAGNOSTIC>"})
        if (embedding and fault == "jev_503") or (
            not embedding and fault in {"planner_503", "once"}
        ):
            if fault == "once":
                self.fault = None
            return web.json_response({"error": "<PRIVATE_DIAGNOSTIC>"}, status=503)
        port = 18660 if embedding else 18667
        response = await self.upstream.post(
            LOCAL + str(port) + req.path,
            content=payload,
            headers={"Content-Type": "application/json"},
        )
        return web.Response(
            body=response.content,
            status=response.status_code,
            content_type="application/json",
        )


async def host(fn, port, stack):
    app = web.Application(client_max_size=64 * 1024**2)
    app.router.add_route("*", "/{path:.*}", fn)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
    await runner.setup()
    stack.push_async_callback(runner.cleanup)
    await web.TCPSite(runner, "127.0.0.1", port).start()


async def launch(root, home, stack, fast):
    cfg = load(root / "accept/preview.json")
    assert cfg["execution_enabled"] is False
    cfg.update(
        base_url=f"{LOCAL}{MODEL}/v1",
        fusion_router_url=f"{LOCAL}{MODEL}/v1",
        output_dir=str(home / "brain"),
        execution_workspace_root=str(home / "requests"),
        fusion_evidence_dir=str(home / "traces"),
    )
    cfg["reliability"].update(
        model_timeout=2 if fast else 45, complex_timeout=2 if fast else 90
    )
    durable_json(home / "profile.json", cfg)
    log = stack.enter_context((home / "app.log").open("wb"))
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        "-m",
        "robot_agent_brain",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        str(BRAIN),
        "--ols-url",
        LOCAL + "18650",
        "--gateway-url",
        LOCAL + str(DOC),
        "--config",
        str(home / "profile.json"),
        "--joint-inventory",
        str(root / "live/catalog/joints.json"),
        stdout=log,
        stderr=log,
    )

    async def close():
        if proc.returncode is None:
            proc.terminate()
        await asyncio.wait_for(proc.wait(), 30)

    stack.push_async_callback(close)
    client = await stack.enter_async_context(
        httpx.AsyncClient(base_url=LOCAL + str(BRAIN), trust_env=False, timeout=40)
    )
    for _ in range(150):
        if proc.returncode is not None:
            raise RuntimeError(f"Brain stopped, see {home}/app.log")
        try:
            r = await client.get("/brainCapabilities")
            if r.status_code == 200:
                return client
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.35)
    raise RuntimeError("acceptance worker did not start")


async def main(root, out):
    out.mkdir(parents=True, exist_ok=False)
    scene = load(root / "accept/natural1-sim_truth/0-job.json")["body"]["scene"]
    report = []
    async with AsyncExitStack() as stack:
        proxy = FaultProxy(
            await stack.enter_async_context(
                httpx.AsyncClient(trust_env=False, timeout=105)
            )
        )
        world = World()
        await host(world.respond, DOC, stack)
        await host(proxy.respond, MODEL, stack)
        for group, names in {
            "short": ["delay", "planner_503", "bad_envelope", "malformed"],
            "live": ["once", "jev_503", "continue", "cancel"],
        }.items():
            async with AsyncExitStack() as server:
                home = out / group
                home.mkdir()
                client = await launch(root, home, server, group == "short")
                run = Run(home, client, world)
                for idx, fault in enumerate(names):
                    world.reset(scene)
                    await run.activate()
                    first = (
                        "请问桌子上有几个苹果？"
                        if idx % 2 == 0
                        else "How many apples are on the table?"
                    )
                    follow = "把苹果改成蓝色" if idx % 2 == 0 else "把香蕉改成绿色"
                    proxy.calls = []
                    ticket = fault in {"continue", "cancel"}
                    proxy.fault = "planner_503" if ticket else fault
                    trial = await run.turn(first)
                    calls = proxy.calls
                    proxy.calls = []
                    proxy.fault = None
                    assert not world.lease and not trial["commits"]
                    action = None
                    if ticket:
                        action = await run.turn(
                            "继续" if fault == "continue" else "cancel"
                        )
                        expected = "answered"
                        assert (
                            action["result"]["outcome"] == expected
                            and not action["commits"]
                            and action["public_reply"]
                        )
                    resumed = await run.turn(follow, new=not ticket)
                    durable_json(
                        home / (fault + ".json"),
                        {
                            "fault": fault,
                            "trial": trial,
                            "calls": calls,
                            "action": action,
                            "resumed": resumed,
                            "recovery_calls": proxy.calls,
                        },
                    )
                    r = trial["result"]
                    public = trial["public_reply"] or ""
                    clean = bool(public.strip()) and not any(
                        s in public
                        for s in (
                            "<PRIVATE_DIAGNOSTIC>",
                            "Traceback",
                            "http://",
                            "Error:",
                            "QwenProviderError",
                            "model_timeout",
                            "internal_failure",
                        )
                    )
                    ok = all(
                        [
                            not world.lease,
                            resumed["commits"] == 1,
                            bool(resumed["public_reply"]),
                            clean,
                            r["outcome"]
                            == (
                                "answered"
                                if group == "live" and not ticket
                                else "failed"
                            ),
                            (group != "short" and not ticket)
                            or sum(c["component"] == "planner" for c in calls) == 2,
                        ]
                    )
                    report.append(
                        {
                            "case": fault,
                            "result": r["outcome"],
                            "code": (r.get("error") or {}).get("code"),
                            "language": r.get("response_language"),
                            "recovery": r.get("recovery"),
                            "reply": public,
                            "clean": clean,
                            "planner": sum(c["component"] == "planner" for c in calls),
                            "jev": sum(c["component"] == "jev" for c in calls),
                            "ms": trial["ms"],
                            "resume_commits": resumed["commits"],
                            "resume_outcome": resumed["result"]["outcome"],
                            "restored": action and action["public_reply"],
                            "pass_checks": ok,
                        }
                    )
                    durable_json(out / "summary.json", report)
    if any(not row["pass_checks"] for row in report):
        raise SystemExit(1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("out", type=Path)
    opts = ap.parse_args()
    asyncio.run(main(opts.root.resolve(), opts.out.resolve()))
