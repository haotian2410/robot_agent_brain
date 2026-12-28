"""Offline frame manifest and sequential deduplicated VLM captures for V4.5."""

import hashlib
import sys
import time
from pathlib import Path

import httpx
from graph_vlm import observe, write
from jsonschema.exceptions import ValidationError

# Matching first and last frames from public, genuine robot episodes.
MECHANISM = ["B000_001", "B000_011", "B000_033", "B000_037", "B051_014"]
MOVING = ["B004_011", "B023_016", "B023_025", "R033_079", "R052_000"]
SIM = ["06", "21", "15", "30", "27"]
BRAIN = Path(__file__).resolve().parents[3]
DATA = BRAIN.parent / "robot_agent_real/runs/decomposition_audit/20261216-174720/data"
PREV = BRAIN / "var/fusion-v44/20261226-131101/regression/modes/B/sim_vision"


def photo(key, after=False):
    if key in SIM:
        return PREV / key / "rgb.png"
    return DATA / (key + ("z" if after else "") + ".jpg")


def frame_cache(run, path):
    return (
        Path(run)
        / "single_task/frames"
        / hashlib.sha256(Path(path).read_bytes()).hexdigest()
    )


def capture(run):
    run = Path(run)
    root = run / "scene_memory"
    root.mkdir(parents=True, exist_ok=True)
    records = []
    for key in MECHANISM + MOVING + SIM:
        for end in [False] if key in SIM else [False, True]:
            path = photo(key, end)
            cache = frame_cache(run, path)
            records.append(
                {"episode": key, "end": end, "path": str(path), "folder": str(cache)}
            )
    write(root / "frames.json", records)
    for i, entry in enumerate(records, 1):
        while (root / "pause").exists():
            time.sleep(3)
        for n in range(2):
            try:
                o = observe(entry["path"], entry["folder"], with_meta=True)
                print(
                    i,
                    entry["episode"],
                    entry["end"],
                    int(o["latency_ms"]),
                    o["replay"],
                    [
                        (t["kind"], t["color"], t.get("open_state"))
                        for t in o["objects"]
                    ],
                    flush=True,
                )
                break
            except (
                OSError,
                ValueError,
                httpx.HTTPError,
                KeyError,
                ValidationError,
            ) as e:
                print(i, entry["episode"], n, repr(e), flush=True)
                if n:
                    break
                time.sleep(2)


if __name__ == "__main__":
    capture(sys.argv[1])
