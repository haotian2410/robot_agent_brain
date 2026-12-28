"""Export an offline review page for the three paired evaluations, after scoring only."""

import json
from base64 import b64encode
from pathlib import Path

from shared45 import R, digest, read, rows

from transfer.metrics import (
    MODES,
    NAMES,
    RUNS,
    describe,
    info,
    label,
    mainset,
    plan_state,
)
from transfer.paths import OUT
from transfer.replay import CATEGORIES, observation


def dataset():
    inventory, assets, cases = {}, {}, []
    idx = {t: {(q["id"], q["mode"]): q for q in mainset(t)} for t in RUNS}
    near = read(OUT / "near/index.json")

    def media(path):
        raw = path.read_bytes()
        key = digest(raw)
        if key not in assets:
            if raw.startswith(b"\x89PNG"):
                kind = "png"
            elif raw.startswith(b"\xff\xd8"):
                kind = "jpeg"
            else:
                raise ValueError(path)
            assets[key] = f"data:image/{kind};base64," + b64encode(raw).decode()
        return key

    for c in rows("eval"):
        if c["category"] not in CATEGORIES:
            continue
        k = c["id"]
        group = {"id": k, "text": c["text"], "modes": []}
        for mode in MODES:
            src = c["modes"][mode]
            raw = media(Path(src["image"]))
            item = {
                "name": NAMES[mode],
                "mode": mode,
                "photo": raw,
                "expected": info(src["expected"]),
                "stages": [],
                "objects": src["objects"],
            }
            if mode != "sim_truth" and raw not in inventory:
                images = []
                for fresh, base in [
                    (False, R / "single_task/frames"),
                    (True, OUT / "round2/frames"),
                ]:
                    obs = observation(c, mode, fresh)
                    assert obs["image_sha256"] == raw
                    images.append(
                        {
                            "picture": media(base / raw / "numbered.png"),
                            "objects": obs["objects"],
                            "obs": obs["observation_id"],
                        }
                    )
                inventory[raw] = images
            for t, name in RUNS.items():
                q = idx[t][k, mode]
                assert q["sha"] == raw and not q["dispatchable"] and not q["executed"]
                if mode != "sim_truth":
                    assert q["obs_id"] == inventory[raw][int(t == "round2")]["obs"]
                state = plan_state(t, q, near)
                stage = {
                    "title": name,
                    "decision": label(q),
                    "why": describe(q),
                    "status": "ok"
                    if q["correct"]
                    else "wrong"
                    if q["accepted"]
                    else "hold",
                    "args": info(q.get("args")),
                    "mapped": info(q.get("decoded")),
                    "preview": state,
                }
                point = near.get(f"{t}/{mode}/{k}")
                if point:
                    stage["point_ok"] = point["valid"]
                    if point["method"] == "geometry":
                        stage["placement"] = point["geometry"]
                    else:
                        d = OUT / "near" / point["key"]
                        stage["placement"] = {
                            "points": [
                                json.loads(
                                    read(f)["response"]["choices"][0]["message"][
                                        "content"
                                    ]
                                ).get("placements", [])
                                for f in sorted(d.glob("call-*.json"))
                            ],
                            "errors": point["errors"],
                        }
                        if point["valid"]:
                            stage["result"] = media(d / "placements.png")
                stage["raw"] = {
                    key: q.get(key)
                    for key in (
                        "gate",
                        "task",
                        "args",
                        "trace",
                        "decoded",
                        "expected",
                        "diff",
                        "matched",
                        "error",
                        "obs_id",
                    )
                }
                item["stages"].append(stage)
            group["modes"].append(item)
        cases.append(group)
    assert len(cases) == 100 and sum(len(c["modes"]) for c in cases) == 300
    return {"cases": cases, "inventory": inventory, "assets": assets}


def gallery():
    payload = json.dumps(
        dataset(), ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    template = Path(__file__).with_name("gallery.html").read_text()
    assert template.count("{{EVIDENCE}}") == 1
    (OUT / "evidence.html").write_text(
        template.replace("{{EVIDENCE}}", payload.replace("<", r"\u003c"))
    )


if __name__ == "__main__":
    gallery()
