"""Replay V4.5 frame sequences with current frozen, hash-bound RGB inventories.

No network calls. Historical outcomes are never supplied to the tracking logic.
Manual anchors are read only by scoring after all four rounds of a case finish.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections import Counter
from copy import deepcopy
from pathlib import Path
from statistics import median
from time import perf_counter

from robot_agent_brain.v4.vision import RealVisionProvider, write
from robot_agent_brain.world.perception import inventory, visible
from robot_agent_brain.world.store import WorldStore, _iou

BASE = Path("../robot_agent_brain/var/fusion-v45/20261226-225315/scene_memory")


def load(path):
    return json.loads(path.read_text())


class Recording:
    def __init__(self, record):
        self.record = record
        self.stages = []

    def _call(self, stage, *args, **kwargs):
        if stage != "inventory":
            raise ValueError(
                f"Missing recording for {stage}. Never use a global response for a crop."
            )
        self.stages.append(stage)
        return {"objects": deepcopy(self.record["objects"])}


def assign(rows, marks, phase):
    # Same greedy one-to-one >=0.30 IoU matching as V4.5's graph_replay.compare.
    scores = sorted(
        [
            (_iou(row["bbox_2d"], pair[phase]), name, row["id"])
            for name, pair in marks.items()
            for row in rows
        ],
        reverse=True,
    )
    result = {}
    for score, name, eid in scores:
        if score >= 0.3 and name not in result and eid not in result.values():
            result[name] = eid
    return result


def score(frames, marks):
    before = assign(frames[0]["visible"], marks, 0)
    second = next(f for f in frames if f["hash"] != frames[0]["hash"])
    after = assign(second["visible"], marks, 1)
    pending = assign(
        second["pending_rows"], {k: v for k, v in marks.items() if k not in after}, 1
    )
    output = []
    for name in marks:
        left, right = before.get(name), after.get(name)
        if left is None or right is None:
            result = "unbound"
        elif left == right:
            result = "retained"
        elif left in after.values() or right in before.values():
            result = "wrong_link"
        else:
            result = "fragmented"
        output.append(
            {
                "anchor": name,
                "before": left,
                "after": right,
                "outcome": result,
                "pending_local_id": pending.get(name) if left is not None else None,
            }
        )
    return output


def inject(store, wid, mode, condition):
    if condition == "scene_reset":
        store.retire(wid)
        wid += "-next"
        store.ensure(wid, mode)
        return wid, {"injected": "scene_reset"}
    state = store.snapshot(wid)
    rows = visible(state, "R")
    if condition == "simulated_mechanism":
        rows = [r for r in rows if r.get("open_state") in ("open", "closed")]

        def area(row):
            a, b, c, d = row["bbox_2d"]
            return (c - a) * (d - b)

        rows.sort(key=area, reverse=True)
    if condition == "camera_moved":
        action, changes = "navigation_confirmed", {"region_id": "new-region"}
    elif condition not in {
        "unknown_outcome",
        "held_conflict",
        "failed",
        "simulated_mechanism",
    }:
        return wid, None
    elif not rows:
        return wid, {"injected": "unbound"}
    else:
        target = rows[0]["id"]
        if condition == "simulated_mechanism":
            action = "mechanism_confirmed"
            changes = {
                "entity_id": target,
                "open_state": "open" if rows[0]["open_state"] == "closed" else "closed",
            }
        elif condition == "held_conflict":
            action = "grasp_confirmed"
            changes = {"entity_id": target, "arm": "arm1"}
        else:
            action = "execution_failed"
            changes = {"arm": "arm1", "entity_id": target, "reason": condition}
    store.predict(
        wid, "q", {"world_revision": state["world_revision"], "changes": changes}
    )
    assert store.snapshot(wid) == state
    packet = {
        "source": "control",
        "robot_id": "R",
        "event_id": "mock",
        "request_id": "q",
        "event_type": action,
        "changes": changes,
        "base_revision": state["world_revision"],
    }
    store.apply(wid, packet)
    assert not store.snapshot(wid)["robots"]["R"]["observation_id"]
    return wid, {
        "injected": action,
        "changes": changes,
        "prediction_changed_confirmed": False,
    }


def scenario(folder, index, case, work):
    key = case["key"]
    condition = case["condition"]
    mode = case["mode"]
    trial = folder / "replays" / f"{index:02}-{key}"
    trial.mkdir(exist_ok=True, parents=True)
    store = WorldStore(work / "state.db")
    wid = f"w-{index}"
    store.ensure(wid, mode)
    outputs = []
    stale = 0
    for i, reference in enumerate(case["frames"]):
        entry = reference["frame"]
        rgb = Path(entry["path"]).read_bytes()
        digest = hashlib.sha256(rgb).hexdigest()
        assert digest == entry["image_sha256"]
        model = Recording(load(folder / "global" / digest / "result.json"))
        if i == 2:
            store = WorldStore(work / "state.db")
            wid, feedback = inject(store, wid, mode, condition)
        start = perf_counter()
        state = store.snapshot(wid)
        frame = RealVisionProvider(rgb, 1)
        raw = trial / str(i + 1)
        raw.mkdir(exist_ok=True)
        route, changes = inventory(model, raw, frame, state, "R", work / "rgb")
        if not model.stages:
            (raw / "inventory-0.json").unlink(missing_ok=True)
        packet = {
            "source": "brain",
            "robot_id": "R",
            "base_revision": state["world_revision"],
            "event_id": f"frame-{i}",
            "event_type": "observation",
            "changes": changes,
        }
        response = store.apply(wid, packet)
        snap = store.snapshot(wid)
        rows = visible(snap, "R")
        wall = 1000 * (perf_counter() - start)
        view = snap["robots"]["R"]
        assert view["observation_id"] == frame.meta["observation_id"]
        assert len(view["visible_ids"]) == len(rows) == len(set(view["visible_ids"]))
        for r in rows:
            assert r["id"] == response["bindings"][str(r["local_id"])]
        if outputs:
            assert view["observation_id"] != outputs[-1]["observation_id"]
            stale += len(outputs[-1]["visible"])
        outputs.append(
            {
                "route": route,
                "hash": digest,
                "observation_id": view["observation_id"],
                "inventory_calls": len(model.stages),
                "visible": rows,
                "pending": view["pending"],
                "pending_rows": [
                    {"id": r["local_id"], "bbox_2d": r["bbox_2d"]}
                    for r in changes["objects"]
                    if str(r["local_id"]) not in response["bindings"]
                ],
                "wall_ms": wall,
                "single_scan_ms": model.record["ms"],
                "hands": view["hands"],
            }
        )
        write(raw / "snapshot.json", snap)
    marks = load(BASE / "anchor_annotations.json").get(key)
    pairs = score(outputs, marks) if marks else []
    record = {
        "key": key,
        "condition": condition,
        "mode": mode,
        "frames": outputs,
        "feedback": feedback,
        "pairs": pairs,
        "invalidated": stale,
    }
    write(trial / "result.json", record)
    return record


def summarize(groups):
    frames = [f for g in groups for f in g["frames"]]
    reuses = [f["wall_ms"] for f in frames if f["route"] == "reuse"]
    scans = sum(f["inventory_calls"] for f in frames)
    return {
        "groups": len(groups),
        "frames": len(frames),
        "unique_images": len({f["hash"] for f in frames}),
        "routes": dict(Counter(f["route"] for f in frames)),
        "adaptive_calls": scans,
        "avoided_calls": len(frames) - scans,
        "pending_frames": sum(bool(f["pending"]) for f in frames),
        "previous_frame_bindings_expired": sum(g["invalidated"] for g in groups),
        "projected_full_s": sum(f["single_scan_ms"] for f in frames) / 1000,
        "projected_adaptive_s": sum(
            f["inventory_calls"] * f["single_scan_ms"] for f in frames
        )
        / 1000,
        "reuse_wall_median_ms": median(reuses) if reuses else None,
    }


def main(folder):
    groups = []
    cases = []
    previous = load(BASE / "comparisons.json")
    with tempfile.TemporaryDirectory() as work:
        for index, case in enumerate(previous, 1):
            group = scenario(folder, index, case, Path(work))
            groups.append(group)
            routes = " → ".join(f["route"] for f in group["frames"])
            anchors = dict(Counter(pair["outcome"] for pair in group["pairs"]))
            feedback = group["feedback"]
            static = group["condition"] == "stationary"
            initial = group["frames"][0]["visible"]
            passed = not anchors.get("wrong_link") and (
                not feedback or feedback["injected"] != "unbound"
            )
            if static:
                passed &= bool(initial) and all(
                    f["route"] == "reuse" and f["visible"] == initial
                    for f in group["frames"][1:]
                )
            cases.append(
                {
                    "suite": "visual_memory",
                    "id": f"RGB-{index:02d}",
                    "input": f"{group['key']} / {group['condition']}",
                    "passed": passed,
                    "detail": f"{routes} ｜ {anchors or '核验视野与状态一致性'} ｜ 回执 {(feedback or {}).get('injected', '无')}",
                    "ms": round(sum(f["wall_ms"] for f in group["frames"]), 3),
                    "source": "原始 RGB + 新 27B 盘点结果回放，耗时仅含本地回放",
                }
            )
    pairs = Counter(
        p["outcome"]
        for g in groups
        if g["condition"] in ("movement", "articulated_change")
        for p in g["pairs"]
    )
    checks = [
        g["feedback"]
        for g in groups
        if (g["feedback"] or {}).get("prediction_changed_confirmed") is not None
    ]
    summary = dict(
        **summarize(groups),
        unique_matched_pairs=dict(pairs),
        unbound_detail=dict(
            Counter(
                "pending" if p["pending_local_id"] else "no_anchor"
                for g in groups
                if g["condition"] in ("movement", "articulated_change")
                for p in g["pairs"]
                if p["outcome"] == "unbound"
            )
        ),
        static_followup_id_checks=sum(
            3 * len(g["frames"][0]["visible"])
            for g in groups
            if g["condition"] == "stationary"
        ),
        prediction_checks=len(checks),
        prediction_changed_confirmed=sum(
            r["prediction_changed_confirmed"] for r in checks
        ),
        passed=sum(r["passed"] for r in cases),
        by_condition={
            k: summarize([g for g in groups if g["condition"] == k])
            for k in sorted({g["condition"] for g in groups})
        },
        scoring="Passed means fresh view IDs, no wrong link on manually scored anchors, unchanged-frame ID consistency and requested simulated event applied. Missing/split detections are reported separately, not retained identities. Inventory times are estimated using one measured recording per unique image, not live latency. Manual anchors only in scoring.",
    )
    write(folder / "cases.json", cases)
    write(folder / "summary.json", summary)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    main(args.out / "visual_memory")
