"""Paired serial 27B wall-clock probe. Do not share timing artifacts with the frozen inventory."""

import json
import sys
import time
from pathlib import Path

from graph_frames import photo
from graph_state import VisualGraph
from graph_vlm import observe, write


def main(run):
    root = Path(run) / "scene_memory" / "live_latency"
    root.mkdir(parents=True, exist_ok=True)
    for mode, key in [("sim_vision", "21"), ("real", "R033_079")]:
        source = photo(key)
        rows = []
        for strategy in (
            ("always", "adaptive") if key == "21" else ("adaptive", "always")
        ):
            probe = root / mode / strategy
            graph = VisualGraph(probe / "state.json", key, mode)
            for i in range(2):
                folder = probe / str(i + 1)
                if (folder / "wall.json").exists():
                    rows.append(json.loads((folder / "wall.json").read_text()))
                    continue
                records = []

                def detect(path, local, folder=folder, records=records):
                    result = observe(path, folder, local=local, with_meta=True)
                    if result["replay"]:
                        raise RuntimeError("latency probe cannot use cache")
                    records.append(
                        {"ms": result["latency_ms"], "usage": result["usage"]}
                    )
                    return result["objects"]

                start = time.time()
                t = time.perf_counter()
                if strategy == "always":
                    n = len(detect(source, False))
                    route = "global"
                else:
                    frame = graph.refresh(source, i + 1, "fixed", detect)
                    route = frame["route"]
                    n = len(frame["objects"])
                wall = (time.perf_counter() - t) * 1000
                row = {
                    "mode": mode,
                    "key": key,
                    "strategy": strategy,
                    "frame": i + 1,
                    "route": route,
                    "start_s": start,
                    "stop_s": time.time(),
                    "wall_ms": wall,
                    "visible": n,
                    "vlm": records,
                    "interference": "isolated client, other experiment inventory may share GPU/slot",
                }
                write(folder / "wall.json", row)
                print(row, flush=True)
                rows.append(row)
        write(root / mode / "calls.json", rows)
    write(
        root / "calls.json",
        [
            row
            for name in ["real", "sim_vision"]
            for row in json.loads((root / name / "calls.json").read_text())
        ],
    )


if __name__ == "__main__":
    main(sys.argv[1])
