"""Serialize RGB-only inventory calls. Cache raw responses by immutable evidence identity."""

import hashlib
import json
import sys
import time
from pathlib import Path

import httpx
from PIL import Image

from robot_agent_brain.models.qwen_http import QwenHTTPProvider
from robot_agent_brain.v4.vision import mark, write
from robot_agent_brain.world.perception import detect

BASE = Path("../robot_agent_brain/var/fusion-v45/20261226-225315/scene_memory")


def idle(url):
    for _ in range(80):
        if not any(
            q["is_processing"]
            for q in httpx.get(url + "/slots", trust_env=False).json()
        ):
            return
        time.sleep(1)
    raise RuntimeError("shared_model_busy")


if __name__ == "__main__":
    out = Path(sys.argv[1]) / "visual_memory" / "global"
    url = sys.argv[2]
    model = QwenHTTPProvider(url + "/v1", "v46-27b", live_catalog=False)
    photos = json.loads((BASE / "frames.json").read_text())
    photos.append(
        {
            "path": "../robot_agent_real/runs/decomposition_audit/20261216-174720/data/R000_036.jpg"
        }
    )
    for p in photos:
        path = Path(p["path"])
        folder = out / hashlib.sha256(path.read_bytes()).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        if (folder / "result.json").exists():
            continue
        im = Image.open(path).convert("RGB")
        idle(url)
        t = time.monotonic()
        try:
            rows = detect(model, folder, im)
            cost = 1000 * (time.monotonic() - t)
            print(path.name, len(rows), int(cost))
            write(
                folder / "result.json",
                {"image": str(path.resolve()), "ms": cost, "objects": rows},
            )
            mark(im, [dict(r, id=r["ref"]) for r in rows]).save(folder / "numbered.png")
        except Exception as exc:  # noqa: BLE001 - record the isolated trial failure with its evidence
            print(path.name, repr(exc))
