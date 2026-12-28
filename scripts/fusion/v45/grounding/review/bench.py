"""End-to-end, camera-only Task handoffs on frozen RGB inventories.

No box, identity or point quality labels are passed to the runner or used as a
condition of delivery. The second pass pairs requests which could get a point
for a missing role. A disabled actuator cannot be supplied here.
"""

import random
import sys
from copy import copy
from pathlib import Path
from time import perf_counter

from shared45 import digest, freeze, read

from grounding.replay import data, frame_for
from grounding.review.inventory import last_inventory
from grounding.review.runner import PointReview
from grounding.review.slots import ReviewSlots
from grounding.workspace import ROOT

OUT = ROOT / "review_points" / "final"
SIDE = Path(__file__).parent
VERSION = digest(
    {
        name: digest((SIDE / name).read_bytes())
        for name in ("bench.py", "slots.py", "runner.py", "inventory.py", "points.py")
    }
)


class Worker(PointReview):
    parser = None

    def _load_slots(self):
        return copy(self.parser)


def params(entry):
    a = entry["parameters"]
    if entry["skill_name"] == "PickAndPlace":
        return {"s": a["PickUp"], "d": a["PlaceOn"]}
    return {"s": a}


def probe(sp, mode, key, desc, image, arms, source, estimate):
    tag = "estimate" if estimate else "direct"
    identifier = f"{sp}-{mode}-{key}"
    session = f"verified-{tag}-{identifier}"
    dest = OUT / tag / (identifier + ".json")
    if dest.exists():
        row = read(dest)
        assert row["text"] == desc and row["sha"] == digest(Path(image).read_bytes())
        return row
    obs_source = source or {
        "objects": [],
        "camera_id": "replay-rgb",
        "image_sha256": digest(Path(image).read_bytes()),
    }

    if source is None:
        sha = obs_source["image_sha256"]
        raw = ROOT / "photos" / sha
        if (raw / "unusable.json").is_file() and read(raw / "unusable.json")[
            "reason"
        ] == "invalid_box":
            obs_source["objects"] = last_inventory(raw, sha)

    def recognize(path, local):
        assert (
            not local and digest(Path(path).read_bytes()) == obs_source["image_sha256"]
        )
        return obs_source["objects"]

    root = ROOT / "runtime" / "review-bench"
    while (root / digest(session)[:20]).exists():
        session += "-retry"
    with Worker(session, mode, arms, root=root, recognize=recognize) as cli:
        frame = cli.observe(image, 1, obs_source["camera_id"])
        cli.graph.feedback(
            "initial",
            frame["observation_id"],
            "success",
            hands={f"arm{j + 1}": "empty" for j in range(arms)},
        )
        before = cli.graph.snapshot()
        t0 = perf_counter()
        r = cli.turn(desc, session, estimate_missing=estimate)
        ms = round(1000 * (perf_counter() - t0), 3)
        assert (
            not r["dispatchable"] and not r["executed"] and r["requires_control_review"]
        )
        folder = cli.dir / "reviews" / digest(session)
        delivered = r["status"] == "review_required"
        assert delivered == (folder / "task.review.json").exists()
        assert not list(folder.glob("commands*.json"))
        statuses = {}
        info = {}
        placement = None
        task = None
        if delivered:
            assert cli.turn(desc, session, estimate_missing=estimate) == r
            assert len(r["commands"]) == 1
            cmd = r["commands"][0]
            task = cmd["skill_name"]
            info = read(folder / "points.json")
            for k, o in params(cmd).items():
                statuses[k] = o["binding_status"]
                assert bool(o["target_semantics"]["name"].strip())
                if o["needs_localization"]:
                    assert o["target"] is None and o["entity_id"] is None
                    assert bool(o["target_2d"]) == (o["binding_status"] == "estimated")
                else:
                    assert (
                        cli.graph.binding(o["entity_id"], frame["observation_id"])
                        == o["target"]
                    )
                if k == "d" and o["placement_mode"] == "visual":
                    placement = bool(o["placement_2d"])
        assert cli.graph.snapshot() == before
        row = {
            "split": sp,
            "mode": mode,
            "id": key,
            "text": desc,
            "sha": frame["image_sha256"],
            "inventory": bool(source),
            "delivered": delivered,
            "reason": r.get("reason"),
            "skill": task,
            "bindings": statuses,
            "placement": placement,
            "ms": ms,
            "point_ms": info.get("ms", 0),
            "requests": info.get("requested", []),
            "point_error": info.get("error"),
            "proof": str(folder),
        }
        freeze(dest, row)
    return row


def run():
    freeze(OUT / "version.json", {"build": VERSION})
    sample = data("eval")[114]["modes"]["real"]
    sample_obs = frame_for(data("eval")[114], "real", "eval")
    queue = []
    for sp in ("eval", "sim", "real", "blind", "external", "absence", "negative"):
        for c in data(sp):
            for mode, item in c["modes"].items():
                if mode == "sim_truth":
                    continue
                queue.append(
                    (
                        sp,
                        mode,
                        c["id"],
                        c["text"],
                        item["image"],
                        item["arms"],
                        frame_for(c, mode, sp),
                    )
                )
    random.Random(4503).shuffle(queue)
    t0 = perf_counter()
    Worker.parser = ReviewSlots()
    print("parser_ready", perf_counter() - t0, flush=True)
    for m in ("real", "sim_vision"):
        if m == "real":
            image, obs = sample["image"], sample_obs
        else:
            case = next(c for c in data("eval") if c["id"] == "E115")
            image = case["modes"][m]["image"]
            obs = frame_for(case, m, "eval")
        for i, desc in enumerate(
            [
                "把苹果放到托盘里",
                "把托盘放到苹果左边",
                "把蓝色杯子放进篮子里",
                "用右手把左边的红色香蕉放到蓝色水杯右边",
                "Put the red apple into the tray.",
            ]
        ):
            x = probe("example", m, f"sample{i + 1}", desc, image, 2, obs, False)
            print(m, desc, x["bindings"], x["reason"], flush=True)
    if "short" in sys.argv:
        return
    todo = []
    for i, args in enumerate(queue, 1):
        row = probe(*args, False)
        if "unresolved" in row["bindings"].values() and row["split"] != "negative":
            packet = read(Path(row["proof"]) / "task.review.json")
            if any(
                o["reason"] in {"not_observed", "missing_instance"}
                for o in params(packet["commands"][0]).values()
            ):
                todo.append(args)
        if i % 25 == 0:
            print("direct", i, len(queue), "optional", len(todo), flush=True)
    print("direct complete", len(queue), "extra estimates", len(todo), flush=True)
    for i, args in enumerate(todo, 1):
        row = probe(*args, True)
        if i % 10 == 0 or row["point_error"]:
            print(
                "estimate",
                i,
                len(todo),
                row["bindings"],
                row["point_error"],
                flush=True,
            )
    print("finished", len(queue), len(todo), flush=True)


def live_examples():
    """Fresh global perception on one real and one simulated photo. No replay table."""
    for mode in ("real", "sim_vision"):
        dest = OUT / "live" / (mode + ".json")
        if dest.exists():
            continue
        image = data("eval")[114]["modes"][mode]["image"]
        with Worker(
            "review-live-" + VERSION[:8] + mode,
            mode,
            1,
            root=ROOT / "runtime" / "review-live",
        ) as cli:
            start = perf_counter()
            frame = cli.observe(image, 1, "replay-rgb")
            global_ms = 1000 * (perf_counter() - start)
            cli.graph.feedback(
                "mock", frame["observation_id"], "success", hands={"arm1": "empty"}
            )
            before = cli.graph.snapshot()
            entries = []
            for i, text in enumerate(
                ["把苹果放到托盘里", "把托盘放到苹果左边", "把蓝色杯子放进篮子里"]
            ):
                start = perf_counter()
                request = f"{mode}-example-{i + 1}"
                task = cli.turn(text, request)
                elapsed = 1000 * (perf_counter() - start)
                assert (
                    task["status"] == "review_required"
                    and not task["dispatchable"]
                    and not task["executed"]
                )
                assert cli.graph.snapshot() == before
                folder = cli.dir / "reviews" / digest(request)
                entries.append(
                    {
                        "file": str(folder / "task.review.json"),
                        "text": text,
                        "ms": elapsed,
                        "extra_vlm": bool(read(folder / "points.json")["requested"]),
                    }
                )
            freeze(
                dest,
                {
                    "mode": mode,
                    "global_ms": global_ms,
                    "frame": frame,
                    "tasks": entries,
                },
            )
            print(
                "live",
                mode,
                round(global_ms),
                [round(e["ms"]) for e in entries],
                flush=True,
            )


if __name__ == "__main__":
    run()
    if "short" not in sys.argv:
        live_examples()
