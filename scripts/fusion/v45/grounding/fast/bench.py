"""Paired serial experiment. Load first RGB inventories once, re-run every planner.

No planner sees a case number, expected output or filename description. Only
the offline scorer reads the expected fields. Entries always use new sessions.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path
from time import perf_counter

from protocol45 import grade, mock_clear
from shared45 import MODES, digest, freeze, read
from stanza_slots import StanzaSlots

from grounding.fast.data import inventory
from grounding.fast.tables import load
from grounding.fast.policy import heads
from grounding.fast.runner import CameraReview, TruthPreview
from grounding.fast.slots import CameraSlots, TruthSlots
from grounding.review.contract import check_file
from grounding.review.runner import PointReview
from grounding.review.slots import ReviewSlots
from grounding.runner import GroundedPreview, _BoundSlots
from grounding.workspace import ROOT

TYPES = {
    ("r3", True): (GroundedPreview, _BoundSlots),
    ("r3", False): (PointReview, ReviewSlots),
    ("r4", True): (TruthPreview, TruthSlots),
    ("r4", False): (CameraReview, CameraSlots),
}
GROUPS = ("hard", "interference", "original", "new")


def version():
    v = Path(__file__).resolve().parents[2]
    paths = (
        list((v / "grounding").glob("*.py"))
        + list((v / "grounding/review").glob("*.py"))
        + list((v / "grounding/fast").glob("*.py"))
        + list((v / "transfer").glob("*.py"))
    )
    paths += [
        v / p
        for p in [
            "stanza_slots.py",
            "live45.py",
            "protocol45.py",
            "spot45.py",
            "heads45.py",
            "graph_state.py",
        ]
    ]
    return {
        str(f.relative_to(v)): digest(f.read_bytes())
        for f in sorted(paths)
        if not f.name.startswith("test")
        and f.name
        not in ("report.py", "audit.py", "bench.py", "tables.py", "export.py")
    }


def bind_worker(model, truth, parser):
    worker, engine = TYPES[model, truth]

    class Loaded(worker):
        def _load_slots(self):
            slots = engine.__new__(engine)
            slots.parsers = parser.parsers
            slots.trace = {}
            return slots

    return Loaded


def run_one(parser, mode, planner, text, spec, seed, root):
    obs = inventory(spec, mode)
    is_truth = mode == "sim_truth"
    arms = spec["arms"]
    session = digest([seed, mode, planner, text, obs["image_sha256"]])
    # If interrupted, never reuse a completed request as a timing sample.
    while (root / digest(session)[:20]).exists():
        session = digest(session)

    def detect(path, local):
        assert not is_truth and not local
        assert obs["image_sha256"] == digest(Path(path).read_bytes())
        return obs["objects"]

    klass = bind_worker(planner, is_truth, parser)
    init = {} if is_truth else {"recognize": detect}
    with klass(session, mode, arms, root=root, **init) as cli:
        pair = {}
        if is_truth:
            pair = dict(
                obs=obs,
                scene_path=spec.get("scene_path"),
                hand_receipt=mock_clear(obs, arms),
            )
        else:
            frame = cli.observe(spec["image"], 1, obs["camera_id"])
            cli.graph.feedback(
                "initial",
                frame["observation_id"],
                "success",
                hands={f"arm{j + 1}": "empty" for j in range(arms)},
            )
            before = cli.graph.snapshot()
        folder = cli.dir / ("turns" if is_truth else "reviews") / digest(session)
        raw = cli.heads.probe
        captured = []

        def record(*args):
            result = raw(*args)
            captured.append(result["single"])
            return result

        cli.heads.probe = record
        start = perf_counter()
        result = cli.turn(text, session, **pair)
        ms = round((perf_counter() - start) * 1000, 4)
        assert not result["executed"] and not result["dispatchable"]
        assert len(captured) == 1, result
        delivered = result["status"] in ("review_required", "preview")
        advice = 0
        point_ms = 0
        hints = None
        has_ids = None
        access_state = None
        error = None
        cmd = None
        if is_truth:
            raw = read(folder / "raw/stanza.json")
            args = raw["params"]
            assert delivered == (folder / "commands.preview.json").exists()
            if delivered:
                preview = read(folder / "commands.preview.json")
                assert not preview["dispatchable"] and not preview["executed"]
                assert preview["observation_id"] == obs["observation_id"]
                assert len(preview["commands"]) == 1
                cmd = preview["commands"][0]
            file = folder / "point/manifest.json"
            if file.exists():
                estimate = read(file)
                if "vlm" in estimate:
                    info = estimate["vlm"]
                    advice = int(bool(info["requested"]))
                    point_ms = info["ms"]
                    error = info.get("error")
                    hints = bool(estimate["place"].get("placement_2d"))
                else:
                    advice = len(estimate["calls"])
                    point_ms = sum(z["ms"] for z in estimate["calls"])
                    hints = bool(estimate["valid"])
                    error = estimate.get("technical")
        else:
            raw = read(folder / "analysis.json")
            args = raw["parameters"]
            assert delivered == (folder / "task.review.json").exists()
            assert cli.graph.snapshot() == before
            if (folder / "points.json").is_file():
                info = read(folder / "points.json")
                access_state = info.get("access_state")
                point_ms = info.get("ms", 0)
                advice = int(bool(info["requested"]))
                error = info.get("error")
            if delivered:
                entry = check_file(folder / "task.review.json")
                assert entry == result
                cmd = entry["commands"][0]
                if raw["trace"].get("verify_access"):
                    assert access_state == "open"
                if cmd["skill_name"] == "PickAndPlace":
                    parts = cmd["parameters"]
                    has_ids = all(o["target"] is not None for o in parts.values())
                    if parts["PlaceOn"]["placement_mode"] == "visual":
                        hints = bool(parts["PlaceOn"]["placement_2d"])
        if delivered:
            repeat = cli.turn(text, session, **pair)
            # JSON persists integer scene ID keys as strings. Compare wire values.
            wire = json.loads(json.dumps(result, allow_nan=False))
            assert wire == repeat and len(captured) == 1
        assert not (folder / "commands.json").exists()
        return dict(
            mode=mode,
            version=planner,
            sha256=obs["image_sha256"],
            delivered=delivered,
            ms=ms,
            point_ms=point_ms,
            point_calls=advice,
            point_present=hints,
            access_state=access_state,
            point_error=error,
            reason=result.get("reason"),
            gate=captured[0],
            args=args,
            cmd=cmd,
            has_ids=has_ids,
            parse_ms=raw["trace"].get("parse_ms"),
            operands=raw["trace"].get("operands"),
            proof=str(folder),
            dispatchable=False,
            executed=False,
        )


def score(r, group, case):
    rec = dict(
        r,
        group=group,
        id=case["id"],
        text=case["text"],
        lang=case["lang"],
        category=case["category"],
    )
    mode = r["mode"]
    spec = case["modes"][mode]
    positive = group in ("original", "new", "checks", "fresh")
    rec["expected"] = spec["expected"] if positive else None
    if not positive:
        rec.update(
            pass_check=not r["delivered"], diff=["false_task"] if r["delivered"] else []
        )
        return rec
    want = rec["expected"]
    args = r["args"]
    raw = r["gate"]["authorized"]
    if mode == "sim_truth":
        errors, _ = grade(case, mode, inventory(spec, mode), args, raw)
    else:
        # Review-only contract: score the existing fields, not pixel quality.
        errors = []
        if raw != case["task"]:
            errors.append("task")
        if args.get("status") == "fallback":
            errors.append("fallback")
        else:
            for k in ("arm", "r", "m"):
                if args.get(k) != want.get(k, "arm1" if k == "arm" else None):
                    errors.append(k)
        if r["delivered"] and set(r["operands"] or {}) != {"s", "d"}:
            errors.append("roles")
    if r["delivered"]:
        if r["cmd"]["skill_name"] != "PickAndPlace":
            errors.append("skill")
        if r["cmd"]["arm"] != want.get("arm", "arm1"):
            errors.append("cmd_arm")
    rec.update(diff=errors, pass_check=r["delivered"] and not errors)
    return rec


def waiting_for_image_server(group, mode, item_id):
    """Only schedule whole pairs when the vision server is not available.

    This is a scheduling hint from a previous measurement, not planner input.
    A regular run resumes every remaining pair, including unexpected image calls.
    """
    for planner in ("r3", "r4"):
        previous = ROOT / "results/verified" / group / planner / f"{mode}-{item_id}.json"
        if not previous.exists():
            return True
        entry = read(previous)
        if entry["point_calls"] or entry["point_error"] or entry.get("access_state"):
            return True
    return False


def free_for_accelerated_run():
    """Yield at pair boundaries if the dedicated GPU comparison can start."""
    if os.environ.get("PAIR_BACKEND") != "cpu" or os.environ.get("PAIR_YIELD") != "1":
        return False
    try:
        result = subprocess.check_output(
            ["nvidia-smi", "--id=0", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            text=True, timeout=3,
        )
        return int(result.strip()) >= 19800
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def run(tag, groups=GROUPS, *, reverse=False, without_images=False):
    path = ROOT / "results" / tag
    freeze(path / "snapshot.json", version())
    rng = random.Random(47814)
    parser = StanzaSlots()
    print("parser ms", parser.load_ms, flush=True)
    for v in [True, False]:
        heads(v)
    for msg in ("把胶卷放在相册上", "Put the bobbin on the mat."):
        parser.parse(msg)
    root = ROOT / "runtime" / tag
    for group in groups:
        tasks = [(c, m) for c in load(group) for m in MODES]
        rng.shuffle(tasks)
        # Keep the permutation exactly paired, including skipped stress sets.
        if reverse and group not in ("original", "new", "checks","fresh"):
            continue
        start = perf_counter()
        for ix, (case, mode) in enumerate(tasks):
            if without_images and waiting_for_image_server(group, mode, case["id"]):
                continue
            ran_image = False
            for planner in ("r3", "r4") if ix % 2 == int(reverse) else ("r4", "r3"):
                dest = path / group / planner / (mode + "-" + case["id"] + ".json")
                if dest.is_file():
                    row = read(dest)
                    assert row["text"] == case["text"] and Path(row["proof"]).is_dir()
                    continue
                observed = run_one(
                    parser, mode, planner, case["text"], case["modes"][mode], tag, root
                )
                if without_images and (observed["point_calls"] or observed["point_error"]):
                    print("defer to image server", group, mode, case["id"], flush=True)
                    continue
                row = score(observed, group, case)
                ran_image |= bool(row["point_calls"])
                if row["point_calls"]:
                    row["vision_backend"] = os.environ.get("PAIR_BACKEND", "unspecified")
                freeze(dest, row)
                if (
                    row["point_error"]
                    or group in ("interference", "hard", "blind", "stress")
                    and row["delivered"]
                ):
                    print(
                        "REVIEW",
                        group,
                        planner,
                        mode,
                        row["id"],
                        row["reason"],
                        row["point_error"],
                        flush=True,
                    )
            if ran_image and free_for_accelerated_run():
                print("GPU available. Ended at pair boundary for separate timings.",flush=True)
                return False
            if (ix + 1) % 30 == 0:
                print(
                    group,
                    ix + 1,
                    "pairs of",
                    len(tasks),
                    "seconds",
                    round(perf_counter() - start, 1),
                    flush=True,
                )
    return True


if __name__ == "__main__":
    groups = [g for g in sys.argv[2:] if g not in ("--reverse", "--no-vlm")] or GROUPS
    done = run(
        sys.argv[1],
        groups,
        reverse="--reverse" in sys.argv[2:],
        without_images="--no-vlm" in sys.argv[2:],
    )
    opposite = os.environ.get("PAIR_REVERSE")
    if done and opposite:
        if not opposite.isidentifier() or opposite == sys.argv[1]:
            raise ValueError("invalid counterbalance tag")
        run(opposite,groups,reverse=True)
