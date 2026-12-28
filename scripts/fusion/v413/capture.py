import hashlib
import json
import sys
import time
from pathlib import Path

from PIL import Image

from robot_agent_brain.v4.vision import write
from robot_agent_brain.world import perception
from scripts.fusion.v412.capture import QwenHTTPProvider, idle

out = Path(sys.argv[1]) / ("refresh" if "--original" in sys.argv else "new")
repair = "--repair" in sys.argv
if repair:
    # Only used for secondary measurements for frames that failed protocol.
    # This process is separate from the application and never overwrites a success.
    perception.PROMPT += "\n请简短列举，每个实例只列一次。省略不明确的可选信息。完成可见主体清单后立即结束，最多列 20 项。"
    perception.SCHEMA["properties"]["objects"]["maxItems"] = 20
if "--original" in sys.argv and not (out / "frozen.json").exists():
    from scripts.fusion.v413.compare import dataset

    out.mkdir(exist_ok=True)
    write(
        out / "frozen.json",
        [
            {
                "index": int(k[3:]),
                "paths": [r["image"] for r in frames],
                "sha": [
                    hashlib.sha256(Path(r["image"]).read_bytes()).hexdigest()
                    for r in frames
                ],
            }
            for k, goal, frames in dataset(out.parent)
            if k.startswith("old")
        ],
    )

url = sys.argv[2]
model = QwenHTTPProvider(url + "/v1", "v46-27b", live_catalog=False)
for r in json.loads((out / "frozen.json").read_text()):
    for j, (f, sha) in enumerate(zip(r["paths"], r["sha"])):
        folder = out / f"{r['index']:02d}" / str(j)
        folder.mkdir(exist_ok=True, parents=True)
        if not repair and (
            (folder / "inventory-0.json").exists()
            or (folder / "first-failure.txt").exists()
        ):
            continue
        if (folder / "result.json").exists():
            continue
        assert hashlib.sha256(Path(f).read_bytes()).hexdigest() == sha
        im = Image.open(f).convert("RGB")
        try:
            idle(url)
            t = time.monotonic()
            rows = perception.detect(model, folder, im)
            cost = round(1000 * (time.monotonic() - t))
            write(
                folder / "result.json",
                {"image": f, "sha": sha, "ms": cost, "objects": rows, "repair": repair},
            )
            print(folder, len(rows), cost)
        except Exception as e:  # noqa: BLE001 - preserve per-frame failure
            if not repair:
                (folder / "first-failure.txt").write_text(repr(e))
            print(folder, repr(e)[:250])
