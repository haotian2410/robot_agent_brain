"""Use sealed RGB detections to separate changes in planning from changes in perception."""

import json
import os
import time
from pathlib import Path

import httpx
from photo_bench import Recorder, save
from policy411 import activate

from robot_agent_brain.v4 import layout, placement, vision


def main():
    root = Path(os.environ["A"]) / "photos"
    dest = root / "fixed_observation"
    dest.mkdir()
    results = []
    with (
        activate(),
        httpx.Client(
            base_url="http://127.0.0.1:8167", timeout=120, trust_env=False
        ) as client,
    ):
        for c in json.loads((root / "bench/frozen_cases.json").read_text()):
            if not c["source_box"]:
                continue
            source = root / "rgb_final" / c["id"]
            obs = json.loads((source / "objects.json").read_text())
            provider = vision.RealVisionProvider(
                (source / "original.rgb").read_bytes(), obs["camera_id"]
            )
            assert provider.meta["image_sha256"] == obs["image_sha256"] == c["sha256"]
            provider.meta["observation_id"] = obs["observation_id"]
            numbered = vision.mark(provider.image, obs["objects"])
            folder = dest / c["id"]
            folder.mkdir()
            model = Recorder(client, folder)
            text = c["text"]
            row = {"id": c["id"], "text": text, "source": str(source)}
            start = time.perf_counter()
            try:
                planner = placement.VisualPlacementPlanner(
                    model, folder, provider, obs, numbered
                )
                direct = (
                    layout.direct_layout(planner, text, None, 1, {})
                    if layout.layout_candidate(text, "real")
                    else None
                )
                if direct is not None:
                    plan, cmds, groups, _state = layout.compile_layout(
                        planner, direct, 1, {}
                    )
                else:
                    plan = vision._task_plan(
                        model, folder, numbered, obs, text, None, 1, {}
                    )
                    cmds, groups, _state = vision.compile_preview(
                        plan, obs["objects"], 1
                    )
                    if groups:
                        planner.plan(groups, text)
                row.update(
                    status=plan["status"], skills=plan["skills"], points=planner.points
                )
                if len(planner.points) == 1:
                    x, y = planner.points[0]["point_xy"]
                    row["hit"] = any(
                        a <= x <= r and b <= y <= f for a, b, r, f in c["regions"]
                    )
                save(folder / "objects.json", obs)
                save(
                    folder / "commands.preview.json",
                    dict(
                        commands=cmds,
                        **provider.meta,
                        dispatchable=False,
                        executed=False,
                    ),
                )
                save(
                    folder / "manifest.json",
                    dict(**provider.meta, **plan, dispatchable=False, executed=False),
                )
            except (ValueError, KeyError, httpx.HTTPError) as exc:
                row.update(status="error", error=str(exc)[:200])
            row.update(
                ms=round((time.perf_counter() - start) * 1000, 2),
                calls=len(model.calls),
            )
            results.append(row)
            save(dest / "results.json", results)
            print(
                row["id"],
                row.get("status"),
                row.get("points"),
                row.get("hit"),
                flush=True,
            )


if __name__ == "__main__":
    main()
