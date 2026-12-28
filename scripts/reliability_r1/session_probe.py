"""Isolated multi-round HTTP rehearsal. No control requests, all model outputs local."""

import asyncio
import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestServer
from http_burst import ROOT, cli, decision, envelope, post, result


async def main():
    if not __debug__:
        raise RuntimeError("Probe requires assertions")
    dest = (
        Path(os.environ["RR"]).resolve() / "regression" / ("consecutive-" + uuid4().hex)
    )
    assert dest.is_relative_to(ROOT / "var/reliability-r1")
    dest.mkdir(parents=True)
    print(dest, flush=True)
    (dest / "inventory.json").write_text("{}")
    events, rounds, pending, unexpected = [], [], [], []

    async def relay(request):
        if request.path != "/v1/chat/completions":
            if request.method != "GET":
                unexpected.append(request.path)
            return web.json_response({}, status=404)
        body = await request.json()
        stage = body["response_format"]["json_schema"]["name"]
        code = 503 if pending and pending[0] == stage else 200
        events.append(dict(stage=stage, status=code))
        if code == 503:
            pending.pop(0)
            return web.json_response(
                {"error": "unexpected Traceback /tmp/r1-probe PRIVATE"}, status=503
            )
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

    server = web.Application()
    server.router.add_route("*", "/{tail:.*}", relay)
    async with TestServer(server) as gateway:
        endpoint = str(gateway.make_url("/")).rstrip("/")
        config = dict(
            provider="qwen",
            planner="recipe",
            model="mock",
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
        examples = []
        sid = None
        for batch in range(int(os.environ.get("SOAK_BOOTS", "4"))):
            async with cli(dest, endpoint) as client:
                if not sid:
                    sid = (
                        await post(
                            client,
                            "/sessions",
                            {"runtime_mode": "real", "browserID": "b"},
                        )
                    )["sessionID"]
                else:
                    for msg, out in examples[::12]:
                        task = (await post(client, "/startTask", msg))["taskID"]
                        assert (
                            task == out["taskID"]
                            and (await result(client, task)) == out
                        )

                async def run(text, expected, nt=False):
                    before = len(events)
                    msg = envelope(sid, "real", None, str(len(rounds) + 1), text)
                    if nt:
                        msg["new_task"] = True
                    tasks = await asyncio.gather(
                        post(client, "/startTask", msg), post(client, "/startTask", msg)
                    )
                    key = tasks[0]["taskID"]
                    assert tasks[1]["taskID"] == key
                    val = await result(client, key)
                    samples = events[before:]
                    examples.append((msg, val))
                    row = dict(
                        boot=batch + 1,
                        task=key,
                        text=text,
                        expect=expected,
                        outcome=val["outcome"],
                        reply=val["reply"],
                        recovery=val.get("recovery"),
                        events=samples,
                    )
                    with (dest / "turns.jsonl").open("a") as f:
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    rounds.append(row)
                    assert (
                        val["outcome"] == expected
                        and not val.get("executed")
                        and not val.get("commitReceipts")
                    )
                    assert (
                        val["reply"].strip()
                        and "PRIVATE" not in json.dumps(val)
                        and val.get("recovery", {}).get("state")
                        and not pending
                    )
                    assert (await post(client, "/startTask", msg))["taskID"] == key
                    return val

                if batch == 0:
                    await run("Put the tool in the tray.", "plan_ready", True)
                else:
                    p = await run("status", "answered")
                    assert p["recovery"]["can_retry"]
                    await run("继续", "plan_ready")
                for q in range(13):
                    p = await run("status" if q % 2 else "任务进度", "answered")
                    assert p["recovery"]["state"] == "planned_only"
                    assert not rounds[-1]["events"]
                await run("cancel", "answered")
                p = await run("任务进度", "answered")
                assert "没有" in p["reply"]
                for period in range(int(os.environ.get("SOAK_CYCLES", "9"))):
                    pending.extend(["observation_v8"] * 2)
                    p = await run("把工具放进托盘。", "failed", True)
                    assert p["recovery"]["can_retry"]
                    for j in range(2):
                        p = await run("status", "answered")
                        assert p["recovery"]["can_retry"]
                    await run("resume", "plan_ready")
                    pending.extend(["task_skills"])
                    await run("Put the tool into the tray.", "plan_ready", True)
                    await run("取消", "answered")
                pending.extend(["task_skills"] * 2)
                await run("Put the tool into the tray.", "failed", True)
                print("boot", batch + 1, "turns", len(rounds), flush=True)
    assert not unexpected
    with closing(sqlite3.connect(dest / "state" / "agent_tasks.sqlite3")) as db:
        assert db.execute("pragma integrity_check").fetchone()[0] == "ok"
        assert db.execute("select count(1),sum(terminal) from tasks").fetchone() == (
            len(rounds),
            len(rounds),
        )
    lost = [
        x["task"]
        for index, x in enumerate(rounds)
        if x["text"] in ("status", "任务进度")
        and ("没有" in x["reply"] or "no pending" in x["reply"].lower())
        and rounds[index - 1]["text"] != "cancel"
    ]
    summary = dict(
        turns=len(rounds),
        boots=batch + 1,
        simulated=True,
        status_lost=lost,
        held_back=Counter(str(t["status"]) for t in events),
        outcomes=Counter(x["outcome"] for x in rounds),
        model_calls=len(events),
        writes=unexpected,
    )
    print(summary, flush=True)
    (dest / "audit.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    assert not lost


if __name__ == "__main__":
    asyncio.run(main())
