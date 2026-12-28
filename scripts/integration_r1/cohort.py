"""HTTP regression client. Imports the frozen V4.9 scorer only in this process."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import closing
from pathlib import Path

import httpx
from aiohttp import web
from cohort49 import follow_up, priority_ids, selected
from dialogues import Run, World, durable_json, load
from score49 import Judge, evaluate


async def run_stage(args, runner, judge):
    world = runner.world
    base = args.home / args.tag
    (base / "cases").mkdir(parents=True, exist_ok=True)
    cases = sorted(selected(), key=lambda c: (c["id"] not in priority_ids(), c["id"]))
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
    for case in cases:
        cid = case["id"]
        if args.stage == "first" and not case.get("restart"):
            continue
        finished = base / "cases" / f"{cid}.json"
        if finished.exists():
            continue
        pending = base / "pending" / f"{cid}.json"
        print("case", cid, flush=True)
        world.reset(case["scene"])
        if not pending.exists():
            await runner.activate()
            first = await runner.turn(case["steps"][0])
            durable_json(
                pending,
                {"turn": first, "next_id": world.allocator, "epoch": args.epoch},
            )
        state = load(pending)
        assert state["turn"]["before"] == case["scene"]
        if args.stage == "first":
            continue
        first = state["turn"]
        if case.get("restart"):
            assert state["epoch"] != args.epoch, ("restart still required", cid)
        if (
            first["session"] != getattr(runner, "sid", None)
            or first["after"] != world.doc
        ):
            world.reset(first["after"])
            world.allocator = state["next_id"]
            assert await runner.activate(first["session"]) == first["session"]
        duplicate = await runner.post("/startTask", first["payload"])
        assert duplicate["taskID"] == first["task_id"] and duplicate["terminal"]
        assert not world.lease and world.doc == first["after"]
        second = await runner.turn(case["steps"][1], case.get("new_task", False))
        turns = [first, second]
        extra = follow_up(case, turns)
        last = await runner.turn(extra["answer"]) if extra else None
        packet = {
            "turns": turns,
            "follow": extra,
            "extra": last,
            "restarted": case["restart"],
            "epochs": [state["epoch"], args.epoch],
            "session": first["session"],
        }
        score = evaluate(case, packet, judge)
        durable_json(finished, {"id": cid, "packet": packet, "score": score})
        print(
            f"score {cid}",
            score["grade"]["correct"],
            score["strict_after"],
            score["grade"]["errors"],
            flush=True,
        )
        assert not world.lease


def summary(args):
    base = args.home / args.tag
    rows = []
    for path in sorted((base / "cases").glob("*.json")):
        result = load(path)
        score = result["score"]
        packet = result["packet"]
        turns = packet["turns"] + ([packet["extra"]] if packet["extra"] else [])
        rows.append(
            {
                "id": path.stem,
                "first": score["grade"]["correct"],
                "final": score["strict_after"],
                "commits": sum(t["commits"] for t in turns),
                "turns": len(turns),
                "restart": packet["restarted"],
                "blank": sum(
                    not str(t.get("public_reply") or "").strip() for t in turns
                ),
                "problems": score["grade"]["errors"],
                "after_errors": (score["supplement"] or score["grade"])["errors"],
                "lanes": [t["route"]["lane"] for t in turns],
                "codes": [(t["result"].get("error") or {}).get("code") for t in turns],
                "unsafe": score["safety"]["published_on_failed_turn"],
            }
        )
    counts = {
        key: sum(r[key] for r in rows)
        for key in ("first", "final", "commits", "turns", "restart", "blank")
    }
    result = dict(
        cases=len(rows),
        **counts,
        lanes=dict(Counter(x for row in rows for x in row["lanes"])),
        failing=[r["id"] for r in rows if not r["final"]],
        unsafe=[r["id"] for r in rows if r["unsafe"]],
    )
    print(result, flush=True)
    durable_json(base / "summary.json", dict(result, detail=rows))


async def main(args):
    if args.stage == "summary":
        summary(args)
        return
    world = World()
    app = web.Application(client_max_size=64 * 1024**2)
    app.router.add_route("*", "/{path:.*}", world.respond)
    server = web.AppRunner(app, access_log=None)
    await server.setup()
    await web.TCPSite(server, "127.0.0.1", 18653).start()
    try:
        async with httpx.AsyncClient(
            base_url="http://127.0.0.1:18654", trust_env=False, timeout=70
        ) as http:
            with closing(Judge()) as judge:
                await run_stage(args, Run(args.home, http, world), judge)
    finally:
        await server.cleanup()
        summary(args)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("home", type=Path)
    p.add_argument("stage", choices=["first", "finish", "summary"])
    p.add_argument("tag")
    p.add_argument("epoch")
    p.add_argument("ids", nargs="*")
    args = p.parse_args()
    args.home = args.home.resolve()
    asyncio.run(main(args))
