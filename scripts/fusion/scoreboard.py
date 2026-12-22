"""Aggregate *independent* evidence, never infer a motion or a correct plan from UI success.

Suite names are explicit so a later replay cannot silently supersede a first attempt.
Input files are private test evidence created by evidence.py, check_memory.py and
the matrix-specific target/skill/scene checkers. A manual disposition can annotate
but does not delete an automatic verdict.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

BLOCKED = {"blocked", "unavailable", "dependency", "prior_blocker", "gateway",
           "outside_review", "unsupported_assembly", "unsupported", "skip"}
GRADES = {"ok", "check", "failed", "review", "brain", *BLOCKED}


def fraction(numerator, denominator):
    return {"passed": numerator, "total": denominator,
            "percent": round(100 * numerator / denominator, 3) if denominator else None}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def grades(folder: Path, name: str):
    result = {}
    for tag in ("effects", "checks", "conversation", "manual"):
        source = folder / (name + "_" + tag + ".json")
        if not source.is_file():
            continue
        file = read(source)
        seen = set()
        for v in (file.values() if isinstance(file, dict) else file):
            task = v.get("task") or v.get("taskID")
            if not task:
                continue
            ok = v.get("ok", v.get("good"))
            verdict = v.get("semantics") or ("ok" if ok is True else "check")
            if verdict not in GRADES or task in seen:
                raise ValueError(f"Invalid or duplicate grade in {source} for {task}: {verdict}")
            if tag == "manual" and not v.get("note"):
                raise ValueError(f"Missing reason for manual disposition of {task}")
            if tag != "manual" and task in result and result[task]["label"] != verdict:
                raise ValueError(f"Conflicting automatic grades for {task}")
            seen.add(task)
            result[task] = {
                "label": verdict, "source": source.name, "note": v.get("note"),
                "automatic": result.get(task, {}).get("label") if tag == "manual" else verdict,
            }
    return result


def flatten(folder: Path, name: str, *, contextual=False):
    if not name or Path(name).name != name or name in {".", ".."}:
        raise ValueError("Expected a local suite name")
    entries = read(folder / (name + "_evidence.json"))
    verified = grades(folder, name)
    memory_path = folder / (name + "_memory.json")
    memory = {r["task"]: r for r in read(memory_path)} if memory_path.is_file() else {}
    calls = set()
    for item in entries:
        if item["suite"] != name:
            raise ValueError(f"Unexpected suite in {name}")
        task = item["task"]
        scoped = verified.get(task, {})
        state = memory.get(task)
        if task and state and state["session"] != item["session"]:
            raise ValueError(f"Cross-session state evidence for {task}")
        if task:
            calls.add(task)
        grade = scoped.get("label", "unreviewed" if task else "unavailable")
        follow_up = contextual and item["turn"] > 1
        # A response can have the right text but an incorrect mutation.
        # Do not credit follow-up recovery without a verified memory record.
        yield {
            "suite": name, "case": item["row"], "turn": item["turn"], "task": task,
            "session": item["session"], "status": item["status"], "code": item["code"],
            "grade": grade, "grading": scoped, "context": follow_up,
            "memory_ok": (bool(state.get("passing")) and state.get("issues") == []) if state else None,
            "sync_ok": bool((item["sync"] or {}).get("ok")),
            "control": item["control"], "folder": item["folder"],
        }
    if unknown := set(verified) - calls:
        raise ValueError(f"{name}: grades for missing tasks {unknown}")


def statistics(entries):
    sent = [r for r in entries if r["task"]]
    decisions = [r for r in sent if r["grade"] not in BLOCKED]
    cases = defaultdict(list)
    for r in entries:
        cases[(r["suite"], r["case"])].append(r)
    complete = [v for v in cases.values() if all(r["grade"] == "ok" and r["task"] for r in v)]
    contextual = [r for r in decisions if r["context"]]
    motions = [control for r in sent for control in r["control"]]
    successful = [c for c in motions if c["matched"] and c["sim_success"]]
    committed = [c for c in successful if c["acknowledged"] and c["verified"]
                 and c["final_scene"] and c["trajectory"] and c["state_writeback"] == "committed"]
    verified = [r for r in sent if r["memory_ok"] is not None]
    return {
        "cases_recorded": len(cases),
        "all_graded_steps_correct": len(complete),
        "rounds_recorded": len(entries),
        "submitted": len(sent),
        "brain": fraction(sum(r["grade"] == "ok" for r in decisions), len(decisions)),
        "all_recorded_brain": fraction(sum(r["grade"] == "ok" for r in entries), len(entries)),
        "status": dict(Counter(r["status"] for r in sent)),
        "grades": dict(Counter(r["grade"] for r in entries)),
        "context": fraction(sum(r["grade"] == "ok" and r["memory_ok"] is True for r in contextual),
                            len(contextual)),
        "memory_receipts": fraction(sum(r["memory_ok"] is True for r in verified), len(verified)),
        "sync": fraction(sum(r["sync_ok"] for r in sent), len(sent)),
        "simulation": fraction(len(successful), len(motions)),
        "simulation_committed_with_files": fraction(len(committed), len(motions)),
        "unassociated_summaries": sum(not m["matched"] for m in motions),
        "simulation_errors": dict(Counter(
            (c["reported_error"] or "unclassified") if c["matched"] else "missing_or_unmatched"
            for c in motions if not (c["matched"] and c["sim_success"]))),
    }


def aggregate(folder, names, *, contextual=(), output="scoreboard.json"):
    if set(contextual) - set(names) or len(names) != len(set(names)) or not names:
        raise ValueError("Suite names must be unique and include the contextual subset")
    ledger = []
    tasks = set()
    requests = set()
    scores = {}
    for name in names:
        rows = list(flatten(folder, name, contextual=name in contextual))
        if not rows:
            raise ValueError(f"No evidence for {name}")
        for row in rows:
            if row["task"] is None:
                continue
            if row["task"] in tasks:
                raise ValueError(f"Task counted twice: {row['task']}")
            tasks.add(row["task"])
            for c in row["control"]:
                if not c.get("request") or c["request"] in requests:
                    raise ValueError("Missing or duplicate simulator request")
                requests.add(c["request"])
        scores[name] = statistics(rows)
        ledger.extend(rows)
    report = dict(sets=scores, total=statistics(ledger), context_sets=list(contextual),
                  evidence=[{k: v for k, v in row.items() if k != "control"} for row in ledger])
    if not output.endswith(".json") or Path(output).name != output:
        raise ValueError("Output must be a local JSON filename")
    (folder / output).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("suites", nargs="+")
    p.add_argument("--context", nargs="+", default=(),
                   help="Dedicated dialogue suites. Score all submitted follow-ups from turn two.")
    p.add_argument("--output", default="scoreboard.json")
    args = p.parse_args()
    result = aggregate(args.root / "audit", args.suites, contextual=args.context, output=args.output)
    for name, scores in [*result["sets"].items(), ("total", result["total"])]:
        rates = " ".join(f"{k}={scores[k]['passed']}/{scores[k]['total']}"
                         for k in ("brain", "context", "sync", "simulation"))
        print(name, rates, "grades", scores["grades"])
