"""Positive-control readout. A still model-scene camera is supplied only for this run."""

import sys
from unittest.mock import patch
from pathlib import Path

import httpx

from paths46 import ROOT, read, save, digest
from offline_camera46 import StaticWorld, OUT, items
from bench46 import store, existing
from runtime46 import Engine, Dual
from service46 import Lab, adapter
from seal46 import check
from review46 import routes, issue
from judge46 import load, objmap
from robot_agent_brain.v4.runtime import rgb_frame


def test_frames():
    check()
    for row in items():
        doc = read(ROOT / "inputs/scenes" / (row["scene"] + ".json"))
        world = StaticWorld(doc, None, row["id"])
        client = adapter(world)
        client.adopt(world.scene)
        frame = rgb_frame(client, world.scene, projections=True)
        ids = sorted(o.scene_object_id for o in frame.instance_boxes)
        assert ids == sorted(int(i) for i in world.ids)
        assert frame.rgb == world.rgb
        print(row["id"], frame.width, frame.height, ids)
        client.client.close()


def run(limit=10):
    check()
    work = OUT / "positive"
    lab = Lab(work / "scratch")
    engine = Engine(lab.svc.app)
    try:
        for row in items()[:limit]:
            key = row["id"]
            frame = read(OUT / "frames" / key / "frame.json")
            doc = read(ROOT / "inputs/scenes" / (row["scene"] + ".json"))
            signature = digest([frame["image_sha"], row["text"], doc])
            record = work / "records" / (key + ".json")
            if existing(record, signature):
                continue
            with httpx.Client(trust_env=False, timeout=5) as c:
                assert c.get("http://127.0.0.1:8167/health").json()["status"] == "ok"
                assert c.get("http://127.0.0.1:8160/health").json()["status"] == "ok"
            with patch("service46.World", lambda scene, colors: StaticWorld(scene, colors, key)):
                lab.start(doc)
                hook = Dual(lab, engine)
                rec = lab.turn(row["text"], hook=hook, retry=True)
            rec.update(id=key, route=hook.trace, frame_sha=frame["image_sha"])
            assert rec["commits"] == 0 and rec["before"] == rec["after"]
            store(record, signature, rec)
            print(
                key,
                rec["route"]["lane"],
                routes(rec),
                issue(rec),
                list(rec["result"].get("_artifact_paths", {})),
                flush=True,
            )
    finally:
        engine.close()
        lab.close()


def judge(partial=False):
    rows = []
    for row in items():
        key = row["id"]
        path = OUT / "positive/records" / (key + ".json")
        if partial and not path.exists():
            continue
        r = load(path)
        frame = read(OUT / "frames" / key / "frame.json")
        assert r["frame_sha"] == frame["image_sha"] and not r["result"].get("executed") and not r["commits"]
        assert row["text"] == r["text"] and r["retry_checked"]
        files = r["result"].get("_artifact_paths", {})
        arc = {k: str(Path(v).relative_to(ROOT)) for k, v in files.items()}
        task = read(Path(files["preview"])) if "preview" in files else {}
        member_ids = {int(n) for n in frame["instances"]}
        # The reference surface in this standard platform is the worktable. Recover
        # its ID from the initial platform snapshot instead of guessing from a task.
        base = objmap(read(ROOT / "inputs/scenes/table.json"))
        (support_id,) = member_ids.intersection(base)
        movers = sorted(member_ids.difference(base))
        commands = task.get("commands", [])
        mistakes = []
        if task:
            manifest = read(Path(files["manifest"]))
            if (
                not task.get("observation_id")
                or task.get("image_sha256") != frame["image_sha"]
                or str(task.get("camera_id")) != str(frame["camera_id"])
                or task.get("image_size") != [frame["width"], frame["height"]]
                or any(
                    manifest.get(k) != task[k]
                    for k in (
                        "observation_id",
                        "camera_id",
                        "image_size",
                        "image_sha256",
                        "executed",
                        "dispatchable",
                    )
                )
            ):
                mistakes.append("wrong_manifest")
        if routes(r) != ["robot_task"]:
            mistakes.append("domain")
        if not task:
            mistakes.append("no_preview")
        if task and (task.get("executed") is not False or task.get("dispatchable") is not False):
            raise RuntimeError("motion permission changed")
        if len(commands) != len(movers):
            mistakes.append("count")
        sources = []
        points = []
        for j, cmd in enumerate(commands):
            p = cmd["parameters"]
            if cmd["skill_name"] != "PickAndPlace":
                mistakes.append("skill")
            sources.append(p.get("PickUp", {}).get("target"))
            dest = p.get("PlaceOn", {})
            if dest.get("target") != support_id:
                mistakes.append("support")
            point = dest.get("placement_2d", {})
            if (
                point.get("observation_id") != task.get("observation_id")
                or point.get("camera_id") != task.get("camera_id")
                or point.get("image_sha256") != frame["image_sha"]
                or point.get("image_size") != [frame["width"], frame["height"]]
                or point.get("coordinate_system") != "image_normalized_1000"
            ):
                mistakes.append("wrong_observation")
            xy = point.get("point_xy", [])
            if len(xy) != 2 or not all(0 <= v <= 1000 for v in xy):
                mistakes.append("coordinates")
            points.append(xy)
        if sorted(sources, key=str) != sorted(movers, key=str):
            mistakes.append("membership")
        if len(set(map(tuple, points))) != len(points):
            mistakes.append("duplicate_pixel")
        rows.append(
            dict(
                id=key,
                text=row["text"],
                status=issue(r),
                route=routes(r),
                ready=not mistakes,
                proof=str(path.relative_to(ROOT)),
                files=arc,
                ms=r["ms"],
                errors=mistakes,
                members=sources,
                points=points,
                frame=f"camera/frames/{key}/observation.png",
            )
        )
    save(OUT / "readout.json", rows)
    print("checks", sum(r["ready"] for r in rows), len(rows), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] and sys.argv[1] == "frames":
        test_frames()
    elif sys.argv[1:] and sys.argv[1] == "review":
        judge()
    else:
        run(int(sys.argv[1]) if sys.argv[1:] else 10)
        judge(partial=True)
