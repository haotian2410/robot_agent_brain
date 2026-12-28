"""Offline HTTP regression of 200 R1 dialogues. Exact archived Qwen outputs,
live JEV, Stanza and Brain, disposable gateway and SQLite. No control ports."""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
from collections import defaultdict
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from aiohttp import web

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts/integration_r1"))
from dialogues import Run, World, durable_json, load
from faults import host

URL = "http://127.0.0.1:"


class Tape:
    def __init__(self, regression, records):
        ids = {t["task_id"] for v in records.values() for t in v["turns"]}
        self.traces = defaultdict(dict)
        for file in (regression / "traces").glob("*/*.json"):
            if file.parent.name == "decision_router":
                continue
            trace = load(file)
            if trace["task_id"] in ids:
                by_stage = self.traces[trace["task_id"]]
                stage = trace["call"]["stage"]
                assert stage not in by_stage
                by_stage[stage] = (file, trace)
        self.active = None
        self.calls = []

    async def respond(self, req):
        payload = await req.json()
        stage = payload.get("response_format", {}).get("json_schema", {}).get("name")
        entry = self.traces[self.active].get(stage)
        if not entry:
            self.calls.append({"unexpected": stage})
            return web.json_response(
                {"error": "no archived output for call"}, status=422
            )
        file, trace = entry
        prior = trace["request"]
        self.calls.append(
            {
                "source": str(file),
                "stage": stage,
                "exact": payload == prior,
                "prompt_exact": payload["messages"][0] == prior["messages"][0],
                "schema_exact": payload.get("response_format")
                == prior.get("response_format"),
                "user_exact": payload["messages"][1] == prior["messages"][1],
            }
        )
        return web.json_response(
            {
                "choices": [
                    {"finish_reason": "stop", "message": {"content": trace["response"]}}
                ]
            }
        )


async def server(stack, args, home, name):
    cfg = load(args.base / "regression/profile.json")
    assert not cfg["execution_enabled"]
    cfg.update(
        base_url=URL + str(args.port + 3) + "/v1",
        output_dir=str(home / "brain"),
        fusion_evidence_dir=str(home / "traces"),
        execution_workspace_root=str(home / "requests"),
    )
    assert cfg["fusion_router_url"] == "http://127.0.0.1:18660/v1"
    durable_json(home / "profile.json", cfg)
    await launch(
        stack,
        home,
        name,
        [
            sys.executable,
            "-u",
            "-m",
            "robot_agent_brain",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
            "--gateway-url",
            URL + str(args.port + 1),
            "--ols-url",
            URL + str(args.port + 2),
            "--config",
            str(home / "profile.json"),
            "--joint-inventory",
            str(args.base / "resources/joints.json"),
        ],
    )
    client = await stack.enter_async_context(
        httpx.AsyncClient(base_url=URL + str(args.port), trust_env=False, timeout=60)
    )
    for _ in range(100):
        try:
            if (await client.get("/brainCapabilities")).status_code == 200:
                return client
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.3)
    raise RuntimeError("Brain unavailable")


async def launch(stack, home, name, cmd, cwd=ROOT):
    log = stack.enter_context((home / (name + ".log")).open("ab"))
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, stdout=log, stderr=log)

    async def end():
        if proc.returncode is None:
            proc.terminate()
        await asyncio.wait_for(proc.wait(), 30)

    stack.push_async_callback(end)


def grade(case, prior, turns):
    errors = []
    for step, (before, now) in enumerate(
        zip(prior["turns"], turns, strict=True), start=1
    ):
        checks = {
            "outcomes": now["result"]["outcome"] == before["result"]["outcome"],
            "diagnosis": (now["result"].get("error") or {}).get("code")
            == (before["result"].get("error") or {}).get("code"),
            "commits": now["commits"] == before["commits"] == now["staged_writes"],
            "objects": now["after"]["objects"] == before["after"]["objects"],
            "reply": bool(now["public_reply"]),
            "replay": now["model_calls"] == before["model_calls"]
            and sorted(c.get("stage", "unexpected") for c in now["calls"])
            == sorted(
                stage
                for stage, count in before["result"]
                .get("metrics", {})
                .get("model_stage_counts", {})
                .items()
                if stage != "decision_router"
                for _ in range(count)
            )
            and all(c.get("exact") for c in now["calls"]),
        }
        errors.extend(f"{step} {k}" for k, v in checks.items() if not v)
    return {
        "suite": "dialogue",
        "id": case,
        "input": " → ".join(t["text"] for t in turns),
        "passed": not errors,
        "detail": ", ".join(errors)
        or ("跨重启，场景和回执匹配" if prior["restarted"] else "场景和回执匹配"),
        "ms": round(sum(t["ms"] for t in turns), 2),
        "source": f"dialogue/cases/{case}.json",
    }


async def run(args):
    home = args.out / "dialogue"
    home.mkdir(exist_ok=True, parents=True)
    regression = args.base / "regression"
    records = {
        f.stem: load(f)["packet"]
        for f in sorted((regression / "run-06/cases").glob("*.json"))
    }
    assert len(records) == 200
    archived = Tape(regression, records)
    w = World()
    async with AsyncExitStack() as stack:
        await host(w.respond, args.port + 1, stack)
        await host(archived.respond, args.port + 3, stack)
        server_dir = args.base / "stack/ols-regression"
        data = home / "ols"
        data.mkdir(exist_ok=True)
        for f in (server_dir / "data").iterdir():
            if f.is_dir():
                if not (data / f.name).exists():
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
                str(args.port + 2),
                "--data-dir",
                str(data),
            ],
            server_dir,
        )
        for phase in (0, 1):
            async with AsyncExitStack() as processes:
                client = await server(processes, args, home, "brain-" + str(phase))
                runner = Run(home, client, w)
                for case, row in records.items():
                    if args.ids and case not in args.ids:
                        continue
                    if not phase and not row["restarted"]:
                        continue
                    completed = home / "cases" / (case + ".json")
                    if completed.exists():
                        continue
                    prior = home / "first" / (case + ".json")
                    w.reset(row["turns"][0]["before"])
                    if prior.exists():
                        first = load(prior)
                        w.reset(first["after"])
                        w.allocator = first["allocator"]
                        await runner.activate(first["session"])
                        assert (await runner.post("/startTask", first["payload"]))[
                            "taskID"
                        ] == first["task_id"]
                        turns = [first]
                    else:
                        await runner.activate()
                        turns = []
                    print(case, phase, flush=True)
                    for entry in row["turns"][len(turns) :]:
                        archived.active = entry["task_id"]
                        archived.calls = []
                        turn = await runner.turn(entry["text"], entry["new_task"])
                        turn.update(calls=archived.calls, allocator=w.allocator)
                        turns.append(turn)
                        if len(turns) == 1:
                            durable_json(prior, turn)
                            if not phase:
                                break
                    if phase:
                        result = grade(case, row, turns)
                        durable_json(completed, {"turns": turns, "result": result})
                        print(
                            "score",
                            case,
                            result["passed"],
                            result["detail"],
                            flush=True,
                        )
    cases = [load(f)["result"] for f in sorted((home / "cases").glob("*.json"))]
    durable_json(home / "results.json", cases)
    print("passing", sum(r["passed"] for r in cases), "total", len(cases))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--base", type=Path, default=ROOT / "var/integration-r1/20261228-0047"
    )
    parser.add_argument("--port", type=int, default=18751)
    parser.add_argument("--ids", nargs="*")
    args = parser.parse_args()
    args.out = args.out.resolve()
    asyncio.run(run(args))
