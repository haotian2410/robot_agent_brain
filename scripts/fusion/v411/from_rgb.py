"""End-to-end RGB-only smoke tests, separate from the frozen point-only benchmark."""

import json
import os
import time
from pathlib import Path

import httpx
from jsonschema import ValidationError
from photo_bench import Recorder, digest, save
from policy411 import activate

from robot_agent_brain.v4 import vision


def main():
    root = Path(os.environ["A"]) / "photos"
    cases = json.loads((root / "bench/frozen_cases.json").read_text())
    dest = root / "rgb_verified"
    dest.mkdir()
    rows = []
    with (
        activate(),
        httpx.Client(
            base_url="http://127.0.0.1:8167", timeout=120, trust_env=False
        ) as client,
    ):
        for case in cases:
            if not case["source_box"]:
                continue
            photo = (root / case["scene"] / case["file"]).read_bytes()
            assert digest(photo) == case["sha256"]
            folder = dest / case["id"]
            record = Recorder(client, folder)
            start = time.perf_counter()
            item = {"id": case["id"], "text": case["text"]}
            try:
                result = vision.preview(
                    record,
                    folder,
                    vision.RealVisionProvider(photo, "offline-rgb"),
                    case["text"],
                    mode="real",
                )
                assert not result["dispatchable"] and not result["executed"]
                item.update(status=result["status"], skills=result["semantic_steps"])
                if result["visual_placement"]:
                    points = json.loads((folder / "placement_order.json").read_text())
                    item["points"] = [p["point_xy"] for p in points]
                    if len(points) == 1:
                        x, y = points[0]["point_xy"]
                        item["hit"] = any(
                            a <= x <= c and b <= y <= d
                            for a, b, c, d in case["regions"]
                        )
            except (httpx.HTTPError, ValueError, KeyError, ValidationError) as exc:
                item.update(status="error", error=str(exc)[:400])
            item.update(
                elapsed_ms=round((time.perf_counter() - start) * 1000, 1),
                calls=len(record.calls),
            )
            rows.append(item)
            print(item, flush=True)
            save(dest / "results.json", rows)


if __name__ == "__main__":
    main()
