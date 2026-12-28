"""Exercise a frozen *private* edit policy over the real Brain HTTP routes.

One single-session, injection-only service per process. Never import these
temporary adapters into a production worker. No control endpoint is configured.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from contextlib import ExitStack
from unittest.mock import patch
from uuid import uuid4

import integrated
from aiohttp.test_utils import TestClient, TestServer

from robot_agent_brain.web.protocol import digest
from robot_agent_brain.web.service import create_http_app


async def check(fast_only, version):
    ports = set()
    integrated.endpoints(fast=fast_only, isolated_http=ports)
    import fastreg48
    import service46
    from guard_r3 import WithEvidence
    from paths46 import ROOT, read, save
    from replay48 import Candidate, selected

    if version == 49:
        from policy49 import activate
    else:
        from policy48 import activate

    dest = ROOT / ("http" + str(version)) / uuid4().hex
    print(dest, flush=True)
    lab_client = Candidate("v" + str(version), dest / "runtime")
    lab = lab_client.lab
    svc = lab.svc
    original = svc.execute
    assert not svc.config.execution_enabled and not svc.supervisor.spec
    tests = []
    found = set()
    for suite, kind, old, raw in fastreg48.sample():
        if (
            suite == "edits"
            and old["v47"]["accepted"]
            and kind not in found
            and old["v47"]["signature"]["commits"]
        ):
            tests.append((kind, raw["before"], [raw["text"]], True))
            found.add(kind)
    assert len(found) == 4
    if not fast_only:
        tests.extend(
            (c["id"], c["scene"], c["steps"], False)
            for c in selected()
            if c["id"] in {"V021", "V041", "V075"}
        )
    rows = {}
    report = []

    def execute(identifier):
        if isinstance(svc.tasks, integrated.Publication):
            return original(identifier)
        request = svc.tasks.get(identifier)["payload"]
        assert request["sessionID"] == lab.sid
        hook = WithEvidence(lab, lab_client.engine)
        with activate():
            row = lab.turn(
                request["command"],
                hook=hook,
                retry=True,
                new=request["new_task"],
                request_id=request["clientRequestID"],
            )
            row["route"] = hook.trace
            rows[identifier] = row
        return []

    try:
        with ExitStack() as stack:
            stack.enter_context(integrated.integration())
            stack.enter_context(patch.object(svc, "execute", execute))
            stack.enter_context(patch.object(service46.service, "check_ols", lab.catalog.check))
            async with TestClient(TestServer(create_http_app(svc))) as http:
                ports.add(http.server.port)

                async def post(url, payload):
                    resp = await http.post(url, json=payload)
                    assert resp.status == 200, (url, resp.status, await resp.text())
                    return await resp.json()

                async def get(url):
                    resp = await http.get(url)
                    assert resp.status == 200, (url, resp.status, await resp.text())
                    return await resp.json()

                for key, scene, steps, fast in tests:
                    sid = lab.start(scene)
                    active = await post("/sessions", {"browserID": "b", "sessionID": sid})
                    assert active["sessionID"] == sid
                    for text in steps:
                        before = lab.world.world()
                        payload = {
                            "sessionID": sid,
                            "browserID": "b",
                            "command": text,
                            "language": "zh-CN" if any("\u4e00" <= x <= "\u9fff" for x in text) else "en-US",
                            "scene": before,
                            "sceneDigest": digest(before),
                            "clientRequestID": uuid4().hex,
                        }
                        submitted = await post("/startTask", payload)
                        i = submitted["taskID"]
                        assert (await post("/startTask", payload))["taskID"] == i
                        async with asyncio.timeout(180):
                            while True:
                                status = await get(f"/queryTaskState?taskID={i}")
                                if status["terminal"]:
                                    break
                                await asyncio.sleep(0.05)
                        result = await get(f"/queryTaskResult?taskID={i}")
                        assert (await post("/startTask", payload))["taskID"] == i
                        assert result == await get(f"/queryTaskResult?taskID={i}")
                        await asyncio.wait_for(svc.queue.join(), 10)
                        assert i in rows, result
                        trial = rows.pop(i)
                        assert trial["fresh"] and trial["retry_checked"] and trial["commits"] <= 1
                        assert trial["after"] == read(lab.current)["scene"]
                        assert not result.get("executed") and not lab.world.trajectories
                        assert result["outcome"] == trial["result"]["outcome"]
                        assert trial["model_calls"].count("context_decomposition") <= 1
                        assert result["outcome"] == "scene_updated" or not trial["commits"]
                        if fast:
                            assert trial["route"]["lane"] == "edit" and not trial["model_calls"]
                            assert trial["commits"] == 1
                        save(dest / f"request-{i}.json", {"receipt": trial, "result": result})
                        item = {
                            "case": key,
                            "instruction": text,
                            "task": i,
                            "lane": trial["route"]["lane"],
                            "result": result["outcome"],
                            "commits": trial["commits"],
                            "calls": trial["model_calls"],
                            "reply": result["reply"],
                        }
                        print(item, flush=True)
                        report.append(item)
                assert not svc.supervisor.failures
                save(
                    dest / "report.json",
                    {
                        "policy": version,
                        "turns": report,
                        "isolation": "injected",
                        "browser": "local fixture",
                        "task_ids": len({r["task"] for r in report}),
                    },
                )
    finally:
        lab_client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast-only", action="store_true")
    parser.add_argument("--policy", choices=(48, 49), type=int, default=48)
    args = parser.parse_args()
    if not __debug__ or not os.environ.get("R1_RUN"):
        raise RuntimeError("source fixtures.sh in an isolated process")
    asyncio.run(check(args.fast_only, args.policy))
