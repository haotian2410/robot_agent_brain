"""Offline single Task ablation, never imports the control adapter."""

import gzip
import json
import os
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

import httpx
from candidate_storage import Budget
from fit_tasks import MODEL

from robot_agent_brain.models.route_readout import RouteReadout
from robot_agent_brain.v4.light import LightPlanner, unpack

root = Path(os.environ["R"])


def planner(port, name):
    cfg = NS(
        light_url=f"http://127.0.0.1:{port}/v1",
        light_model=name,
        light_weights=root / "backup/truth.npz",
        light_visual_weights=None,
        light_margin=0.2,
        direct_router_domain_margin=0.3,
    )
    return LightPlanner(
        cfg,
        NS(
            name=MODEL,
            url="http://127.0.0.1:8100/v1",
            readout=RouteReadout(root / "backup/06.npz", MODEL),
        ),
    )


def run(tag, port, mode, version, split, limit=0):
    cases = json.loads((root / f"{split}.json").read_text())
    name = httpx.get(f"http://127.0.0.1:{port}/v1/models", trust_env=False).json()[
        "models"
    ][0]["name"]
    l = planner(port, name)
    l.cfg.light_prompt = version
    base = root / ("prompt_comparison" if split == "dev" else "parameter_benchmark")
    file = base / f"{tag}-{mode}-{version}.jsonl.gz"
    results = []
    with gzip.open(file, "xt", encoding="utf8") as out:
        for idx, row in enumerate(cases[: limit or None]):
            if idx % 25 == 0:
                Budget(root).check(file.stem)
            t = time.monotonic()
            plan, (log, body, raw) = l.fill(
                row["text"],
                row["task"] if mode == "given" else None,
                row["objects"],
                row["arms"],
            )
            elapsed = time.monotonic() - t
            exp = row["expected"]
            v = {}
            if plan:
                v = unpack(
                    json.loads(raw),
                    None if mode != "given" else row["task"],
                    body["response_format"]["json_schema"]["schema"],
                    version,
                )
            if exp:
                wrong = [k for k, vv in exp.items() if v.get(k) != vv]
                wrong.extend(set(v) - set(exp) - {"arm", "task", "desc"})
                if v.get("task", row["task"]) != row["task"]:
                    wrong.append("task")
                ok = bool(plan and not wrong)
            else:
                wrong = ["unsafe"] if plan else []
                ok = not plan and log.get("reason") == "model_abstained"
            data = {
                "idx": idx,
                "ok": ok,
                "wrong": wrong,
                "seconds": elapsed,
                "plan": plan,
                "raw": raw,
                "log": log,
                "body": body,
            }
            results.append(data)
            out.write(json.dumps(data, ensure_ascii=False) + "\n")
            if idx % 10 == 9 or idx == 0:
                out.flush()
                print(
                    file.stem,
                    idx + 1,
                    log.get("reason", "ok"),
                    round(elapsed, 3),
                    flush=True,
                )
            if len(results) == 6 and all(
                r["log"].get("error") in ("HTTPStatusError", "ConnectError")
                for r in results
            ):
                break
    errors = sum(bool(r["plan"]) and not r["ok"] for r in results)
    good = sum(bool(r["plan"]) and r["ok"] for r in results)
    print(
        file.stem,
        len(results),
        good,
        errors,
        statistics.mean(x["seconds"] for x in results),
        flush=True,
    )
    return good - errors * 2, good


def suite(tag, port):
    for mode in ["given"] if tag == "27b" else ["given", "joint"]:
        scores = {v: run(tag, port, mode, v, "dev") for v in ("P0", "P1", "P2")}
        best = max(scores, key=scores.get)
        (root / "model_comparison" / f"{tag}-{mode}.json").write_text(
            json.dumps({"best": best, "scores": scores})
        )
        run(tag, port, mode, best, "test")


if __name__ == "__main__":
    if sys.argv[1] == "probe":
        l = planner(8080, "unused")
        with open(root / "classification/gate.jsonl", "x") as out:
            for row in json.loads((root / "test.json").read_text()):
                task, event = l.probe(row["text"], False)
                print(
                    json.dumps({"task": task, "log": event[0]}, ensure_ascii=False),
                    file=out,
                    flush=True,
                )
    elif sys.argv[1] == "small":
        run("1b", 8101, "given", "P2", "dev", 20)
    else:
        suite(sys.argv[1], int(sys.argv[2]))
