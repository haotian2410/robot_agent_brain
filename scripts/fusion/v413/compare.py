"""Replay the exact same detector responses across A–F. Labels enter scoring only."""

import json
import sys
import time
from copy import deepcopy
from pathlib import Path

from PIL import ImageStat

from robot_agent_brain.v4.vision import RealVisionProvider, px, write
from robot_agent_brain.world.perception import keep_rgb
from robot_agent_brain.world.review import compare
from robot_agent_brain.world.types import Observation
from scripts.fusion.v412.capture import QwenHTTPProvider, idle
from scripts.fusion.v413.trials import engines


def read(p):
    return json.loads(p.read_text())


GOALS = {
    "06": "请关上烤箱门。",
    "07": "找一下微波炉和水槽。",
    "08": "关上烤箱门。",
    "09": "拿起毛绒玩具。",
    "10": "拉开抽屉。",
    "11": "拿起海绵和西兰花。",
    "12": "请拿起刚才那只玩具鸡。",
    "13": "取出盒里的玩具。",
    "14": "取出那袋零食。",
    "15": "把苹果放进碗里。",
}


def dataset(out):
    orig = out / "visual_memory"
    for f in sorted((orig / "replays").glob("*/result.json"))[5:15]:
        p = f.parent
        key = p.name[:2]
        frames = read(f)["frames"][::2]
        yield (
            "old" + key,
            GOALS[key],
            [read(orig / "global" / r["hash"] / "result.json") for r in frames],
        )
    for entry in read(out / "new/frozen.json"):
        n = entry["index"]
        pair = [out / f"new/{n:02d}/{j}/result.json" for j in (0, 1)]
        if all(p.exists() for p in pair):
            yield (
                f"new{n:02d}",
                f"请帮我找到刚才的{entry['name']}。",
                [read(p) for p in pair],
            )


def inventory(out, key, r, j):
    frame = RealVisionProvider(Path(r["image"]).read_bytes(), 1)
    sha = keep_rgb(out / "media", key, frame.rgb)
    assert sha == r.get("sha", sha)
    data = deepcopy(r["objects"])
    for i in data:
        i["local_id"] = i.pop("ref")
        # Reproduce V4.12 sampling for the control arm only. No current
        # matcher uses this field.
        box = i["bbox_2d"]
        a, b, c, d = px(box[:2], frame.image.size) + px(box[2:], frame.image.size)
        if a < c and b < d:
            dx, dy = (c - a) // 4, (d - b) // 4
            i["appearance"] = ImageStat.Stat(
                frame.image.crop((a + dx, b + dy, c - dx, d - dy))
            ).median
    obs = Observation.model_validate(
        {
            "camera_id": 1,
            "observation_id": f"{key}-{j}",
            "image_ref": sha,
            "image_size": list(frame.image.size),
            "objects": data,
        }
    ).model_dump(exclude_none=True)
    return frame.image, obs


def review(out, folder, key, snapshot, pair, goal, url):
    folder.mkdir(exist_ok=True, parents=True)
    if (folder / "review.json").is_file():
        data = read(folder / "review.json")
        assert data["goal"] == goal
        return data
    image, raw = pair[1]
    data = {"goal": goal, "called": False, "review_ms": 0, "review": {}}
    args = (folder, image, out / "media", snapshot, "R", raw, goal)

    # The dry planner only checks whether any comparison would be requested.
    class Probe:
        def _call(self, *args, **kwargs):
            raise LookupError

    try:
        compare(Probe(), *args)
    except LookupError:
        if not url:
            data["would_call"] = True
            return data
        idle(url)
        model = QwenHTTPProvider(url + "/v1", "v46-27b", live_catalog=False)
        start = time.perf_counter()
        decisions = compare(model, *args)
        data.update(
            called=True,
            review_ms=round((time.perf_counter() - start) * 1000, 2),
            review=decisions,
        )
        print(key, goal, decisions, data["review_ms"], flush=True)
        write(folder / "review.json", data)
    return data


def sequence(out, key, goal, pair, versions, url, invalidated=False):
    name = ("reset-" if invalidated else "") + key
    folder = out / "comparisons" / name
    folder.mkdir(parents=True, exist_ok=True)
    result = {}
    for code, engine in versions.items():
        times = []
        for j in range(3):
            s = {"entities": [], "regions": {}, "robots": {}, "world_id": key}
            g = engine(s, "R", 1)
            g.observation(deepcopy(pair[0][1]))
            if invalidated:
                g.view_invalidated({})
            compare_result = {}
            if code == "F":
                if not j:
                    decision = review(out, folder, key, s, pair, goal, url)
                compare_result = {int(k): v for k, v in decision["review"].items()}
            raw = deepcopy(pair[1][1])
            start = time.perf_counter()
            g = engine(s, "R", 2, "brain", compare_result)
            g.observation(raw)
            times.append(round((time.perf_counter() - start) * 1000, 4))
        result[code] = {
            "ms": times,
            "map": g.bindings,
            "pending": g.robot["pending"],
            "new_ids": len(s["entities"]) - len(pair[0][1]["objects"]),
        }
        if code == "F":
            write(folder / "snapshot.json", s)
            result[code].update(decision)
    write(folder / "trace.json", result)
    return result


def run(out, url):
    variants = engines(out)
    count = 0
    missed = []
    for key, goal, rows in dataset(out):
        pair = [inventory(out, key, r, j) for j, r in enumerate(rows)]
        results = sequence(out, key, goal, pair, variants, url)
        f = results["F"]
        count += int(f.get("called") or f.get("would_call", False))
        if not f.get("called") and not f.get("would_call"):
            missed.append((key, goal, pair))
    print("natural reviews", count)
    # Separate stress test with camera resets. Never combine it with the main track.
    for key, goal, pair in missed:
        if count >= 20:
            break
        f = sequence(out, key, goal, pair, {"F": variants["F"]}, url, True)["F"]
        count += int(f.get("called") or f.get("would_call", False))
    print("total reviews", count)


if __name__ == "__main__":
    run(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None)
