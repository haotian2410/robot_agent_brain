"""Collect per-task evidence from *one* isolated batch without modifying its artifacts.

Recheck a screenshot against the batch Scene and task receipt, independently
of both the runner's success verdict and the UI text. Keep dispatch outcomes
independent of semantic grading, particularly for failed simulations.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path

from PIL import Image
from robot_agent_brain.web.protocol import digest

IDENTITY = ("scene_id", "scene_version", "scene_sub_version", "sceneDigest")


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def in_run(root, path):
    return str(path.relative_to(root)) if path.exists() else None


def matches(data, other):
    return all(data.get(k) is not None and data[k] == other.get(k) for k in IDENTITY)


def snapshot(folder, result):
    identity = load(folder / "scene_identity.json")
    before = load(folder / "before_scene_identity.json")
    scene = load(folder / "scene.json")
    meta = load(folder / "screenshot_metadata.json")
    shot = folder / "screenshot.png"
    receipt = result.get("commitReceipts") or []
    commits = [c for c in receipt if c.get("status") == "committed"]
    issues = []
    if not matches(identity, meta):
        issues.append("capture_identity")
    if meta.get("status") != "captured" or not shot.is_file():
        issues.append("missing_capture")
    else:
        try:
            with Image.open(shot) as pic:
                pic.load()
                if pic.size != (meta.get("width"), meta.get("height")):
                    issues.append("unexpected_dimensions")
                if all(lo == hi for lo, hi in pic.convert("RGB").getextrema()):
                    issues.append("flat_frame")
        except (ValueError, OSError):
            issues.append("damaged_image")
    if not scene or digest(scene) != identity.get("sceneDigest"):
        issues.append("scene_digest")
    # An unanswered bootstrap has no Brain Scene to match, no camera and no
    # transaction. Accept a browser viewport only for the same empty Scene on
    # both sides of the capture, with a matching terminal task and session.
    viewport = meta.get("type") == "empty_browser_viewport"
    if viewport:
        session = load(folder.parents[1] / "session.json")
        state = load(folder / "task_state.json")
        if not (meta.get("source") == "Playwright" and not receipt
                and result.get("outcome") == "clarification_required"
                and result.get("camera_selection_reason") == "no_scene"
                and result.get("executed") is False and meta.get("camera_id") is None
                and state.get("terminal") is True
                and result.get("taskID") == state.get("taskID") == meta.get("task_id")
                and result.get("sessionID") and result["sessionID"] == session.get("sessionID") == meta.get("session_id")
                and scene.get("objects") == [] and scene.get("scene_id") == 0
                and all(result.get(k) in (None, identity[k]) for k in IDENTITY)
                and all(matches(identity, obj) for obj in
                        (before, meta.get("confirmed_before", {}), meta.get("confirmed_after", {})))):
            issues.append("unverified_empty_viewport")
    elif not matches(identity, result):
        issues.append("result_identity")
    if commits and not matches(identity, commits[-1]):
        issues.append("receipt_identity")
    if before and not commits and not matches(identity, before):
        issues.append("changed_without_receipt")
    ids = [c.get("transactionID") for c in commits]
    if len(set(ids)) != len(ids) or (ids and not all(ids)):
        issues.append("receipt_id")
    return dict(camera=meta.get("camera_id"), source=meta.get("type"),
                identity=identity, before=before, issues=issues,
                ok=not issues, image_sha256=sha(shot) if shot.is_file() else None,
                commits=ids, changed=bool(before and not matches(identity, before)))


def controls(root, result):
    """Check the exported ID namespace and command/trajectory/snapshot pairing."""
    steps = (result.get("metrics") or {}).get("steps") or [result]
    seen = set()
    for step in steps:
        if step.get("state") in {"skipped", "not_run", "previously_completed"}:
            continue
        info = step.get("execution") or {}
        ident = info.get("request_id") or step.get("request_id")
        if not ident or ident in seen or Path(str(ident)).name != str(ident) or ident in {".", ".."}:
            continue
        seen.add(ident)
        base = root / "runtime/dispatch" / ident
        if not base.is_dir():
            continue
        inp = load(base / "commands.json")
        out = base / "output"
        final = out / "snapshots/final_scene.json"
        traj = out / "trajectories/execution.traj"
        summary = load(out / "summary.json")
        report_ok = (summary.get("request_id") == inp.get("request_id") == ident and
                     bool(inp.get("commands")) and info.get("request_id", ident) == ident)
        control_ok = report_ok and summary.get("success") is True
        error = info.get("error_code") or (summary.get("failure") or {}).get("error_code")
        yield dict(request=ident, folder=in_run(root, base), matched=report_ok, sim_success=control_ok,
                   acknowledged=bool(info.get("ok") and step.get("executed")),
                   commands=inp.get("commands", []), scene_digest=inp.get("scene_digest"),
                   trajectory=in_run(root, traj), final_scene=in_run(root, final),
                   verified=bool(info.get("state_verified")), frames=summary.get("frame_count"),
                   status=summary.get("status"), holding=info.get("holding_object"),
                   state_writeback=info.get("writeback_status"), discarded=info.get("failure_scene_discarded"),
                   reported_error=error or (result.get("error") or {}).get("code"))


def index_calls(root):
    index = defaultdict(list)
    for path in sorted((root / "diagnostics").glob("*/*.json"), key=lambda p: p.stat().st_mtime_ns):
        data = load(path)
        record = data.get("call") or {}
        usage = record.get("usage") or {}
        task = data.get("task_id")
        if task is None:
            continue
        timings = record.get("server_timings") or {}
        index[str(task)].append(dict(
            stage=record.get("stage"), domain=record.get("understanding_domain"),
            request=record.get("request_id"), status=record.get("status"),
            model=record.get("model"), retry_index=record.get("retry_index") or 0,
            retry_reason=record.get("retry_reason"), error=record.get("error_code"),
            seconds=record.get("elapsed_seconds", record.get("latency_s")),
            prompt_tokens=usage.get("prompt_tokens", record.get("prompt_tokens")),
            cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            computed_tokens=timings.get("prompt_n"),
            completion_tokens=usage.get("completion_tokens", record.get("completion_tokens")),
            prefill_ms=timings.get("prompt_ms"), generation_ms=timings.get("predicted_ms"),
            finish_reason=record.get("finish_reason"), wire_format=record.get("wire_format"),
            prompt_sha=record.get("prompt_sha256"), schema_sha=record.get("schema_sha256"),
            evidence=in_run(root, path)))
    return index


def collect(root, run, calls):
    rows = []
    base = root / run
    pattern = "sessions/*/turns/????/task_result.json"
    if not (base / "sessions").is_dir():
        pattern = "*/" + pattern
    for path in sorted(base.glob(pattern)):
        folder = path.parent
        result = load(path)
        task = result.get("taskID")
        oracle = load(folder / "oracle.json")
        row = folder.parents[1].name
        errors = result.get("error") or {}
        phases = calls.get(str(task), [])
        decision = [call for pg in (result.get("metrics") or {}).get("decomposition_pages", [])
                    for call in pg.get("decisions", [])]
        routes = decision[-1].get("routes", []) if decision else []
        text = folder / "instruction.txt"
        rec = dict(suite=run, row=row, turn=int(folder.name), folder=in_run(root, folder),
                   task=task, session=result.get("sessionID", result.get("session_id")),
                   user=text.read_text().strip() if text.is_file() else load(folder / "start_task.json").get("command"),
                   status=result.get("outcome"), reply=result.get("reply"), code=errors.get("code"),
                   message=errors.get("message"), oracle=oracle.get("status"),
                   recovery=result.get("conversation"), actual_routes=routes,
                   expected=oracle.get("expected_outcome"), calls=phases,
                   control=list(controls(root, result)) if task is not None else [],
                   sync=snapshot(folder, result) if task is not None else None)
        rows.append(rec)
    return rows


def export(root, runs):
    root = root.resolve()
    if any(Path(name).name != name or name in {".", ".."} for name in runs):
        raise ValueError("Run names must be immediate children of the evidence root")
    dest = root / "audit"
    dest.mkdir(exist_ok=True)
    idx = index_calls(root)
    for name in runs:
        rows = collect(root, name, idx)
        if not rows:
            raise ValueError(f"No recorded turns under {name}")
        (dest / (name + "_evidence.json")).write_text(json.dumps(rows, ensure_ascii=False, indent=2))
        with (dest / (name + "_calls.csv")).open("w", encoding="utf-8-sig", newline="") as f:
            writer = None
            for row in rows:
                for call in row["calls"]:
                    item = {key: row[key] for key in ("row","turn","task","session")} | call
                    if writer is None:
                        writer = csv.DictWriter(f, fieldnames=list(item))
                        writer.writeheader()
                    writer.writerow(item)
        sync = [row["sync"] for row in rows if row["sync"]]
        ctl = {d["request"]: d for row in rows for d in row["control"]}
        print(name, "total", len(rows), "recorded", len(sync), "synchronized", sum(s["ok"] for s in sync),
              "reasons", dict(Counter(err for s in sync for err in s["issues"])),
              "controls", len(ctl), "reported_success", sum(c["sim_success"] for c in ctl.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("runs", nargs="+")
    args = parser.parse_args()
    export(args.root, args.runs)
