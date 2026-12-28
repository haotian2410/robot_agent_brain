"""Exercise the actual serve CLI, its two spawned consumers and restart.

Use an isolated root, simulated camera and a loopback model. No controller.
Run from this checkout with src and brain_tests on PYTHONPATH, and RR set.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import sqlite3
import sys
from collections import Counter
from contextlib import asynccontextmanager, closing
from pathlib import Path
from uuid import uuid4

import httpx
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_r1_server_restart import decision, post, result
from test_reliability_r1_modes import envelope

ROOT = Path(__file__).resolve().parents[2]
CLIENTS, REPEATS = 16, 4


@asynccontextmanager
async def cli(dest, gateway):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert port not in (8160, 8167)
    cmd = [
        sys.executable,
        "-m",
        "robot_agent_brain",
        "serve",
        "--port",
        str(port),
        "--config",
        str(dest / "config.json"),
        "--gateway-url",
        gateway,
        "--ols-url",
        gateway,
        "--joint-inventory",
        str(dest / "inventory.json"),
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith("ROBOT_BRAIN_")}
    env["PYTHONPATH"] = str(ROOT / "src")
    with (dest / "cli.log").open("ab") as log:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=ROOT, stdout=log, stderr=log, env=env
        )
        try:
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=12
            ) as c:
                async with asyncio.timeout(20):
                    while True:
                        if proc.returncode is not None:
                            raise RuntimeError(f"serve exited, see {dest}/cli.log")
                        try:
                            ready = (await c.get("/health")).json()
                            view = ready["supervision"]
                            if view["workers"] == 2:
                                assert view["isolation"] == "process"
                                break
                        except httpx.ConnectError:
                            pass
                        await asyncio.sleep(0.05)
                yield c
        finally:
            if proc.returncode is None:
                proc.send_signal(signal.SIGINT)
                try:
                    await asyncio.wait_for(proc.wait(), 12)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                    raise


async def main():
    if not __debug__:
        raise RuntimeError("Checks require assertions")
    dest = Path(os.environ["RR"]).resolve() / "regression" / ("burst-" + uuid4().hex)
    assert dest.is_relative_to(ROOT / "var/reliability-r1")
    dest.mkdir(parents=True)
    print(dest, flush=True)
    (dest / "inventory.json").write_text("{}")
    stages, active, peak = Counter(), 0, 0

    async def relay(request):
        nonlocal active, peak
        if request.path != "/v1/chat/completions":
            if request.method != "GET":
                stages["unexpected_write"] += 1
            return web.json_response({}, status=404)
        body = await request.json()
        stage = body["response_format"]["json_schema"]["name"]
        stages[stage] += 1
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.075)
            return web.json_response(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(decision(stage))},
                        }
                    ]
                }
            )
        finally:
            active -= 1

    server = web.Application()
    server.router.add_route("*", "/{tail:.*}", relay)
    async with TestServer(server) as gateway:
        endpoint = str(gateway.make_url("/")).rstrip("/")
        config = dict(
            provider="qwen",
            planner="recipe",
            model="local-test",
            base_url=endpoint + "/v1",
            scene_id_bits=32,
            scene_platform_object_ids=[0],
            output_dir=str(dest / "state"),
            execution_enabled=False,
            context_mode="v3.1",
            fusion_router_url=endpoint + "/jev/v1",
            structured_output=True,
            understanding_wire_format="compact_v1",
            reliability={"workers": 2, "queue_limit": 32},
        )
        (dest / "config.json").write_text(json.dumps(config, indent=2))
        async with cli(dest, endpoint) as http:

            async def new(i):
                user = f"browser-{i}"
                sid = (
                    await post(
                        http, "/sessions", {"runtime_mode": "real", "browserID": user}
                    )
                )["sessionID"]
                p = envelope(
                    sid, "real", None, "same-key", "Put the first tool into the tray."
                )
                return dict(p, browserID=user)

            async def submit(c, item):
                return (await post(c, "/startTask", item))["taskID"]

            # A fresh task must come from the active session. Activate each
            # in turn and submit duplicates concurrently, without waiting
            # for any planning result before switching to the next session.
            items, keys, ids = [], [], []
            for i in range(CLIENTS):
                p = await new(i)
                items.append(p)
                batch = await asyncio.gather(*(submit(http, p) for _ in range(REPEATS)))
                assert len(set(batch)) == 1
                ids.extend(batch)
                keys.append(batch[0])
            assert len(set(keys)) == CLIENTS
            stale = await http.post(
                "/startTask", json=dict(items[0], clientRequestID="inactive")
            )
            assert stale.json()["error"]["code"] == "session_browser_not_active"
            outcomes = await asyncio.gather(*(result(http, i) for i in keys))
            for o, p in zip(outcomes, items, strict=True):
                assert o["sessionID"] == p["sessionID"]
                assert o["outcome"] == "plan_ready" and not o["executed"], o
            health = (await http.get("/health")).json()["supervision"]
            assert health["storage"] == "ok" and not health["supervisor_failures"]
        async with cli(dest, endpoint) as http:
            again = await asyncio.gather(*(submit(http, p) for p in items))
            assert again == keys
            reread = await asyncio.gather(*(result(http, i) for i in keys))
            assert reread == outcomes
        with closing(
            sqlite3.connect(
                (dest / "state/agent_tasks.sqlite3").as_uri() + "?mode=ro", uri=True
            )
        ) as db:
            ledger = db.execute(
                "SELECT count(*),sum(terminal),count(DISTINCT session) FROM tasks"
            ).fetchone()
            assert ledger == (CLIENTS, CLIENTS, CLIENTS)
        summary = {
            "sessions": CLIENTS,
            "http_submissions": len(ids) + len(again),
            "rejected_inactive": stale.status_code,
            "durable_tasks": ledger[0],
            "terminal": ledger[1],
            "model_stages": stages,
            "in_flight_peak": peak,
            "model": "mock",
            "execution_enabled": False,
            "duplicates_after_restart": len(again),
            "same_results_after_restart": reread == outcomes,
        }
        print(json.dumps(summary))
        assert stages == {"observation_v8": CLIENTS, "task_skills": CLIENTS}
        assert peak == 2
        (dest / "audit.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
