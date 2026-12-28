"""Replay captured RGB evidence only. Manual annotation is used exclusively for scoring."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter

import numpy as np
from graph_frames import MECHANISM, MOVING, SIM, frame_cache, photo
from graph_state import VisualGraph, rect_iou
from graph_vlm import observe, write

# Manually transcribed regions of visible subjects on the raw episode contact sheet.
# A pair identifies the same physical region/instance even if the detector renamed it.
# Zero visible extent = identity cannot be scored at that endpoint.
MARKS = {
    "B000_001": {"oven_door": ([370, 560, 990, 999], [450, 350, 915, 965])},
    "B000_011": {
        "microwave": ([95, 0, 770, 635], [290, 0, 785, 410]),
        "stove": ([0, 370, 340, 770], [0, 370, 380, 790]),
        "sink": ([310, 560, 740, 999], [310, 560, 740, 999]),
    },
    "B000_033": {"oven": ([378, 50, 999, 850], [372, 55, 999, 887])},
    "B000_037": {
        "banana": ([468, 218, 583, 394], [461, 215, 579, 398]),
        "plush": ([90, 500, 198, 655], [90, 500, 198, 655]),
        "drawer": ([256, 204, 885, 826], [415, 211, 917, 830]),
    },
    "B051_014": {
        "corn": ([5, 410, 205, 558], [5, 410, 205, 558]),
        "egg": ([51, 253, 157, 383], [51, 253, 157, 383]),
        "drawer": ([575, 182, 815, 599], [434, 219, 811, 622]),
    },
    "B004_011": {
        "sponge": ([0, 331, 297, 612], [0, 328, 297, 609]),
        "pot": ([235, 397, 515, 702], [235, 397, 515, 702]),
        "brush": ([524, 515, 684, 789], [524, 515, 684, 789]),
        "broccoli": ([653, 360, 746, 487], [236, 184, 330, 332]),
        "red_can": ([640, 42, 790, 282], [640, 42, 790, 282]),
    },
    "B023_016": {
        "green_large": ([64, 426, 240, 655], [64, 426, 240, 655]),
        "green_small": ([227, 464, 395, 672], [227, 464, 395, 672]),
        "toy": ([374, 627, 547, 830], [620, 147, 744, 361]),
    },
    "B023_025": {
        "carrot": ([193, 295, 301, 436], [195, 295, 301, 436]),
        "bowl": ([203, 527, 323, 687], [202, 527, 317, 687]),
        "blue_toy": ([754, 222, 981, 430], [744, 210, 978, 437]),
    },
    "R033_079": {
        "packet": ([392, 186, 615, 353], [463, 673, 650, 881]),
        "cup": ([286, 132, 420, 273], [286, 132, 420, 273]),
        "can": ([203, 157, 302, 336], [203, 157, 302, 336]),
    },
    "R052_000": {
        "cup": ([421, 30, 544, 167], [421, 30, 544, 167]),
        "fruit": ([563, 130, 659, 238], [576, 119, 648, 236]),
        "drawer": ([224, 457, 749, 932], [224, 457, 749, 932]),
    },
}


def compare(first, second, key):
    """Do not count a missing box as a successful ID, or a new number as a wrong merge."""
    marks = MARKS[key]

    def assigned(frame, j):
        # Greedy one-to-one spatial assignment on unambiguous manually located anchors.
        scores = sorted(
            [
                (rect_iou(pair[j], o["bbox_2d"]), k, o["entity_id"])
                for k, pair in marks.items()
                for o in frame["objects"]
            ],
            reverse=True,
        )
        assigned = {}
        for score, k, eid in scores:
            if score >= 0.30 and k not in assigned and eid not in assigned.values():
                assigned[k] = eid
        return assigned

    before, after = assigned(first, 0), assigned(second, 1)
    pairs = []
    for k in marks:
        a, b = before.get(k), after.get(k)
        if a is None or b is None:
            state = "unbound"
        elif a == b:
            state = "retained"
        elif b in before.values() or a in after.values():
            state = "wrong_link"
        else:
            state = "fragmented"
        pairs.append({"anchor": k, "before": a, "after": b, "outcome": state})
    return pairs


def scenarios():
    for key in SIM:
        yield key, "stationary", [0, 0, 0, 0]
    for key in MECHANISM:
        yield key, "articulated_change", [0, 0, 1, 1]
    for key in MOVING:
        yield key, "movement", [0, 0, 1, 1]
    for key in MECHANISM:
        yield key, "simulated_mechanism", [0, 0, 1, 1]
    for key in MOVING:
        yield key, "return_and_restart", [0, 1, 1, 0]
    for key, condition in zip(
        SIM,
        ["unknown_outcome", "held_conflict", "failed", "camera_moved", "scene_reset"],
    ):
        yield key, condition, [0, 0, 0, 0]


def event(graph, frame, key, condition):
    oid = frame["observation_id"]
    if condition == "camera_moved":
        return {"type": condition}
    if condition == "scene_reset":
        graph.reset()
        return {"type": condition}
    rows = frame["objects"]
    if condition == "simulated_mechanism":
        # Pick the largest detected operable instance for a simulated actuation.
        # Unlike scoring, neither endpoint label nor any anchor box is used here.
        rows = [o for o in rows if o.get("open_state") in ("open", "closed")]
        rows.sort(
            key=lambda o: (
                (o["bbox_2d"][2] - o["bbox_2d"][0])
                * (o["bbox_2d"][3] - o["bbox_2d"][1])
            ),
            reverse=True,
        )
    if not rows:
        return {"type": "unable_to_bind"}
    target = rows[0]
    eid = target["entity_id"]
    request = f"synthetic-{key}-{condition}"
    states = {}
    if condition == "simulated_mechanism":
        states[eid] = "closed" if target["open_state"] == "open" else "open"
    before = graph.snapshot()
    graph.predict(request, oid, {"affected": [eid], "mechanisms": states})
    predicted = graph.snapshot()
    mutated = any(
        predicted[field] != before[field]
        for field in ("entities", "confirmed_hands", "frame")
    )
    assert not mutated
    status = {"failed": "failed", "unknown_outcome": "missing"}.get(
        condition, "success"
    )
    hands = (
        {"arm1": eid if condition == "held_conflict" else "empty"}
        if status == "success"
        else None
    )
    graph.feedback(request, oid, status, affected=[eid], hands=hands, mechanisms=states)
    snapshot = graph.snapshot()
    assert snapshot["entities"][str(eid)]["observation"] is None
    return {
        "type": condition,
        "receipt": snapshot["receipts"][request],
        "prediction_changed_confirmed": mutated,
    }


def replay(run, allow_live=False):
    run = Path(run)
    folder = run / "scene_memory"
    write(folder / "anchor_annotations.json", MARKS)
    groups = []
    for j, (key, condition, phases) in enumerate(scenarios(), 1):
        trial = folder / "cases" / f"{j:02}-{key}"
        trial.mkdir(parents=True, exist_ok=True)
        # Start a clean replay, retaining raw responses in the shared evidence cache.
        graph_file = trial / "state.json"
        if graph_file.exists():
            graph_file.unlink()
        mode = "sim_vision" if key in SIM else "real"
        graph = VisualGraph(graph_file, str(j), mode)
        frames = []
        injected = None
        invalidated = 0
        for i, phase in enumerate(phases):
            p = photo(key, phase)
            cache = frame_cache(run, p)
            if not (cache / "observation.json").exists():
                raise RuntimeError(f"missing global evidence for {key} {phase}")
            base = json.loads((cache / "observation.json").read_text())
            calls = []

            def detect(path, local, calls=calls):
                source = (
                    frame_cache(run, path)
                    if not local
                    else folder / "local" / frame_cache(run, path).name
                )
                if not (source / "observation.json").exists() and not allow_live:
                    raise ValueError(f"missing local evidence {source}")
                payload = observe(path, source, local=local, with_meta=True)
                calls.append(
                    {
                        "stage": "local" if local else "global",
                        "folder": str(source),
                        "measured_ms": payload["latency_ms"],
                        "replayed": payload["replay"],
                    }
                )
                return payload["objects"]

            if i == 2:
                graph = VisualGraph(graph_file, str(j), mode)
                if condition not in (
                    "stationary",
                    "movement",
                    "articulated_change",
                    "return_and_restart",
                ):
                    injected = event(graph, frames[-1]["frame"], key, condition)
            t = perf_counter()
            frame = graph.refresh(
                p,
                i + 1,
                "camera",
                detect,
                camera_moved=i == 2 and condition == "camera_moved",
            )
            wall = (perf_counter() - t) * 1000
            snap = graph.snapshot()
            assert len({o["entity_id"] for o in frame["objects"]}) == len(
                frame["objects"]
            )
            for row in frame["objects"]:
                assert (
                    graph.binding(row["entity_id"], frame["observation_id"])
                    == row["id"]
                )
            if frames:
                for row in frames[-1]["frame"]["objects"]:
                    try:
                        graph.binding(
                            row["entity_id"], frames[-1]["frame"]["observation_id"]
                        )
                    except ValueError:
                        invalidated += 1
                    else:
                        raise AssertionError("stale binding escaped")
            frames.append(
                {
                    "frame": frame,
                    "baseline_folder": str(cache),
                    "baseline_ms": base["latency_ms"],
                    "calls": calls,
                    "replay_wall_ms": wall,
                    "confirmed_hands": snap["confirmed_hands"],
                    "pending": snap["pending"],
                }
            )
            write(trial / f"{i + 1}.json", frames[-1])
        pairs = (
            compare(frames[0]["frame"], frames[phases.index(1)]["frame"], key)
            if key in MARKS
            else []
        )
        groups.append(
            {
                "key": key,
                "condition": condition,
                "mode": mode,
                "routes": [x["frame"]["route"] for x in frames],
                "n_rejected_stale_bindings": invalidated,
                "injected": injected,
                "baseline_ms": sum(x["baseline_ms"] for x in frames),
                "projected_refresh_ms": sum(
                    c["measured_ms"] for f in frames for c in f["calls"]
                ),
                "manual_pairs": pairs,
                "frames": frames,
            }
        )
        write(trial / "comparison.json", groups[-1])
        print(j, key, condition, groups[-1]["routes"], flush=True)
    write(folder / "comparisons.json", groups)
    report = report_for(groups)
    write(folder / "summary.json", report)
    return report


def report_for(groups):
    def metrics(entries):
        frames = [f for g in entries for f in g["frames"]]
        calls = [c for f in frames for c in f["calls"]]
        reuses = [f["replay_wall_ms"] for f in frames if f["frame"]["route"] == "reuse"]
        return {
            "groups": len(entries),
            "frames": len(frames),
            "always_scan_calls": len(frames),
            "adaptive_calls": len(calls),
            "avoided_calls": len(frames) - len(calls),
            "global_calls": sum(c["stage"] == "global" for c in calls),
            "local_calls": sum(c["stage"] == "local" for c in calls),
            "reuse": len(reuses),
            "unique_rgb_hashes": len({f["frame"]["image_sha256"] for f in frames}),
            "stale_binding_rejections": sum(
                g["n_rejected_stale_bindings"] for g in entries
            ),
            "projected_baseline_s": sum(g["baseline_ms"] for g in entries) / 1000,
            "projected_adaptive_s": sum(g["projected_refresh_ms"] for g in entries)
            / 1000,
            "replay_cpu_reuse_ms_p50": float(np.median(reuses)) if reuses else None,
            "replay_cpu_reuse_ms_p95": float(np.percentile(reuses, 95))
            if reuses
            else None,
        }

    results = metrics(groups)
    samples = [
        g["injected"]["prediction_changed_confirmed"]
        for g in groups
        if g["injected"] and "prediction_changed_confirmed" in g["injected"]
    ]
    results.update(
        prediction_checks=len(samples), prediction_changed_confirmed=sum(samples)
    )
    results["by_mode"] = {
        m: metrics([g for g in groups if g["mode"] == m])
        for m in ["real", "sim_vision"]
    }
    results["by_condition"] = {
        m: metrics([g for g in groups if g["condition"] == m])
        for m in sorted({g["condition"] for g in groups})
    }
    results["unique_matched_pairs"] = dict(
        Counter(
            a["outcome"]
            for g in groups
            if g["condition"] in ("articulated_change", "movement")
            for a in g["manual_pairs"]
        )
    )
    results["evidence_policy"] = (
        "Offline paired replay. Ten real pre/post pairs and five simulator RGB images. Repeated frames are "
        "intentional. Captures reused by byte hash with prompt signature check. Costs projected by measured "
        "unique-frame calls, including concurrent load, not serial wall latency. Manual region probes use "
        "one-to-one IoU >= 0.30 on 10 unique pairs. Missing anchors are unbound, never correct. "
        "Simulated feedback is not physical evidence."
    )
    return results


if __name__ == "__main__":
    print(replay(Path(sys.argv[1]), "--live" in sys.argv))
