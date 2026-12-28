"""Check UI, queue, ledger, Gateway and simulation snapshots after isolated runs.

Run against the acceptance database, never the interactive user's database.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from robot_agent_brain.web.protocol import digest


def read(path):
    return json.loads(path.read_bytes())


def transforms(scene):
    return {
        obj["object_name_in_scene"]: comp["properties"]
        for obj in scene["objects"]
        for comp in obj["components"]
        if comp["component_type"] == "Transform"
        and not comp["properties"].get("parent")
    }


def compare_frame(frame, scene):
    initial = transforms(scene)
    checked, mismatch = [], []
    for key, pose in frame["objects"].items():
        if key not in initial:
            continue
        checked.append(key)
        td = initial[key]
        dp = max(
            abs(a - b) for a, b in zip(pose["position"], td["position"], strict=True)
        )
        # The quaternion and its negative represent the same orientation.
        dq = min(
            max(
                abs(s * a - b)
                for a, b in zip(
                    pose["quaternion_xyzw"], td["quaternion_xyzw"], strict=True
                )
            )
            for s in [-1, 1]
        )
        if dp > 1e-6 or dq > 1e-6:
            mismatch.append({"object": key, "position": dp, "quaternion": dq})
    return {"compared": checked, "mismatches": mismatch}


def ids(rows):
    return [
        (s.get("transactionID"), s.get("scene_version"), s.get("sceneDigest"))
        for s in rows or ()
    ]


def trace(db, path):
    row = read(path)
    home, number = path.parent, int(path.name.split("-")[0])
    next_path = home / f"{number + 1}-job.json"
    public = read(home / f"{number}-result.json")
    tid = public["taskID"]
    record = db.execute(
        "SELECT payload,terminal,result,verified_receipts FROM tasks WHERE id=?", (tid,)
    ).fetchone()
    source = json.loads(record["payload"])
    stored = json.loads(record["result"])
    commits = stored.get("commitReceipts", [])
    browser_scene = row["body"]["scene"]
    sent = digest(browser_scene)
    captured = digest(source["scene"])
    final = public.get("sceneDigest")
    version = commits[-1]["scene_version"] if commits else source["scene_version"]
    failures = []

    def check(value, code):
        if not value:
            failures.append(code)

    check(
        record["terminal"] and public.get("outcome") == stored.get("outcome"),
        "terminal",
    )
    check(
        row["status"] in (200, 201, 202) and str(tid) == str(row["result"]["task_id"]),
        "submitted_id",
    )
    check(bool((public.get("reply") or "").strip()), "empty_reply")
    check(sent == captured == source["sceneDigest"], "submitted_scene")
    check(
        final == (commits[-1]["sceneDigest"] if commits else captured), "result_digest"
    )
    check(ids(commits) == ids(public.get("commitReceipts")), "http_receipts")
    check(
        ids(commits) == ids(json.loads(record["verified_receipts"] or "[]")),
        "ledger_receipts",
    )
    check(len({x[0] for x in ids(commits)}) == len(commits), "duplicate_transaction")
    if public.get("outcome") in {"plan_ready", "clarification_required"}:
        check(not commits and not public.get("executed"), "preview_mutated")
    if row["body"]["runtime_mode"] == "sim_vision" and not row["body"].get(
        "quickCommandIds"
    ):
        check(
            not public.get("execution_enabled")
            and not public.get("dispatchable")
            and not public.get("executed"),
            "vision_execution",
        )
    terminal_path = home / f"{number}-terminal.json"
    state_path = home / f"{number}-state.json"
    if terminal_path.exists():
        gw = read(terminal_path)
        check(str(gw["task_id"]) == str(tid) and gw["terminal"], "gateway_job")
        check(gw["outcome"] == public["outcome"], "gateway_outcome")
        check(ids(commits) == ids(gw["commit_receipts"]), "gateway_receipts")
    if state_path.exists():
        state = read(state_path)
        check(
            state["scene_version"] == version and state["sceneDigest"] == final,
            "gateway_final",
        )
        check(
            not state.get("lease")
            and not state.get("quarantine")
            and not state.get("recovery_required"),
            "blocked",
        )
    next_scene = read(next_path)["body"]["scene"] if next_path.exists() else None
    if next_scene is not None:
        check(final == digest(next_scene), "next_browser_scene")

    trajectory = None
    control = public.get("execution") or {}
    rid = control.get("request_id")
    if rid:
        frames = home.parent / "requests" / rid / "output/trajectories/frames.jsonl"
        if frames.is_file() and frames.stat().st_size:
            with frames.open() as f:
                first = next(f)
                last = first
                n = 1
                for n, last in enumerate(f, 2):
                    pass
            trajectory = {
                "rows": n,
                "first": compare_frame(json.loads(first), browser_scene),
            }
            check(
                trajectory["first"]["compared"]
                and not trajectory["first"]["mismatches"],
                "initial_control_state",
            )
            if public["executed"] and next_scene:
                trajectory["end"] = compare_frame(json.loads(last), next_scene)
                check(
                    trajectory["end"]["compared"]
                    and not trajectory["end"]["mismatches"],
                    "final_control_state",
                )
    metrics = public.get("metrics") or {}
    route = metrics.get("semantic_profile") or {}
    return {
        "task": tid,
        "folder": home.name,
        "step": number,
        "text": row["body"]["command"],
        "mode": row["body"]["runtime_mode"],
        "lane": route.get("lane"),
        "semantic_ms": route.get("preflight_ms"),
        "stages": metrics.get("model_stage_counts"),
        "reply": public["reply"],
        "outcome": public["outcome"],
        "error": (public.get("error") or {}).get("code"),
        "control": rid,
        "executed": public.get("executed"),
        "input_version": source["scene_version"],
        "final_version": version,
        "receipts": len(commits),
        "sent": sent,
        "brain": captured,
        "after": final,
        "gateway_saved": state_path.exists() and terminal_path.exists(),
        "next_request": bool(next_scene),
        "frames": trajectory,
        "issues": failures,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("home", type=Path)
    parser.add_argument("suites", nargs="+")
    args = parser.parse_args()
    root = args.home / "accept"
    proofs = []
    with closing(
        sqlite3.connect(f"file:{root}/brain/agent_tasks.sqlite3?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        for suite in args.suites:
            jobs = sorted((root / suite).glob("*-job.json"))
            if not jobs:
                raise FileNotFoundError(suite)
            for path in jobs:
                proofs.append(trace(db, path))
    proofs.sort(key=lambda x: int(x["task"]))
    output = args.home / "tests"
    with (output / "browser.csv").open("w", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(proofs[0]))
        writer.writeheader()
        writer.writerows(proofs)
    (output / "browser.json").write_text(
        json.dumps(proofs, ensure_ascii=False, indent=2)
    )
    print(
        "turns",
        len(proofs),
        "gateway snapshots",
        sum(int(p["gateway_saved"]) for p in proofs),
        "same scene next turn",
        sum(int(p["next_request"]) for p in proofs),
        "receipts",
        sum(p["receipts"] for p in proofs),
    )
    failures = [(row["task"], row["issues"]) for row in proofs if row["issues"]]
    print("inconsistencies", failures)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
