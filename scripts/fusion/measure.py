"""Aggregate per-attempt observations without imputing absent timings or replays."""
import argparse
import csv
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path


def profile(values):
    points = sorted(t for t in values if t is not None and not isinstance(t, bool)
                    and isinstance(t, (int, float)) and math.isfinite(t))
    if not points:
        return {"n": 0}
    return {"n": len(points), "mean": statistics.mean(points), "median": statistics.median(points),
            "p95": points[math.ceil(len(points) * .95) - 1], "max": points[-1], "total": sum(points)}


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def write(dest, name, data):
    if data:
        with (dest / name).open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)


def observe(suite, rec, root):
    """Use wall time measured through release. Model, queue and control times may overlap it."""
    metrics = read(root / rec["folder"] / "task_result.json").get("metrics") or {}
    times = metrics.get("task_timing") or {}
    calls = rec.get("calls") or []
    heads = dict(suite=suite, row=rec["row"], turn=rec["turn"], task=rec["task"], session=rec["session"])
    detail = [dict(**heads, order=n, **call) for n, call in enumerate(calls, 1)]
    timing = dict(**heads, outcome=rec["status"], code=rec["code"],
                  calls=len(calls), failed_calls=sum(c.get("status") == "failed" for c in calls),
                  retries=sum((c.get("retry_index") or 0) > 0 for c in calls))
    for key in ("queue_s", "ols_check_s", "acquire_lease_s", "understand_plan_s",
                "before_first_dispatch_s", "agent_through_release_s"):
        timing[key] = times.get(key)
    elapsed = profile(c.get("seconds") for c in calls)
    timing["model_seconds"] = elapsed.get("total") if elapsed["n"] == len(calls) else None
    controls = []
    for item in times.get("control_runs") or []:
        stages = item.get("stages_s") or {}
        controls.append(dict(**heads, request=item.get("request_id"), process_s=stages.get("child_process"),
                             control_s=stages.get("control_run"), perception_s=stages.get("global_perception"),
                             commit_s=item.get("apply_feedback_and_commit_s")))
    return timing, detail, controls


def measure(root, suites, name):
    if any(Path(k).name != k or k in {"", ".", ".."} for k in [*suites, name]):
        raise ValueError("expected local suite and output names")
    dest = root / "audit" / name
    dest.mkdir(parents=True, exist_ok=True)
    stages, turns, controls = [], [], []
    sources = set()
    seen = set()
    for suite in suites:
        filename = root / "audit" / f"{suite}_evidence.json"
        if not filename.is_file():
            raise FileNotFoundError(filename)
        for rec in read(filename):
            if rec.get("task") is None:
                continue
            key = (rec["session"], rec["task"])
            if key in seen:
                raise ValueError(f"duplicate task source {key}")
            seen.add(key)
            timing, detail, runs = observe(suite, rec, root)
            for call in detail:
                if call["evidence"] in sources:
                    raise ValueError("duplicated attempt " + call["evidence"])
                sources.add(call["evidence"])
            turns.append(timing)
            stages.extend(detail)
            controls.extend(runs)
    write(dest, "attempts.csv", stages)
    write(dest, "rounds.csv", turns)
    write(dest, "simulations.csv", controls)
    totals = {}
    for scope in ["overall", *suites]:
        def selected(rows, suite=scope):
            return [row for row in rows if suite == "overall" or row["suite"] == suite]
        subset = selected(turns)
        timings = {key: profile(x[key] for x in subset) for key in (
            "queue_s", "ols_check_s", "acquire_lease_s", "understand_plan_s",
            "agent_through_release_s", "model_seconds")}
        by_domain = defaultdict(list)
        for call in selected(stages):
            by_domain[call.get("domain") or call["stage"]].append(call)
        groups = {}
        for stage, calls in by_domain.items():
            groups[stage] = {"calls": len(calls), "failed": sum(x["status"] == "failed" for x in calls),
                             "retries": sum(x["retry_index"] > 0 for x in calls)}
            for key in ("seconds", "prompt_tokens", "cached_tokens", "computed_tokens",
                        "completion_tokens", "prefill_ms", "generation_ms"):
                groups[stage][key] = profile(x.get(key) for x in calls)
        totals[scope] = {"turns": len(subset), "time": timings, "stages": groups,
                         "simulation_process_seconds": profile(i["process_s"] for i in selected(controls))}
    (dest / "timings.json").write_text(json.dumps(totals, ensure_ascii=False, indent=2))
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("runs", nargs="+")
    parser.add_argument("--name", default="measurements")
    args = parser.parse_args()
    complete = measure(args.root, args.runs, args.name)
    print(complete["overall"]["turns"], "tasks",
          {k: v["calls"] for k, v in complete["overall"]["stages"].items()})
