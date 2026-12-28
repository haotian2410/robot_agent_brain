"""Observation-bound 2-D placement. Stage 1 uses no evaluation boxes/case targets."""

import base64
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import httpx
from benchmark45 import input_context, load
from footprints45 import choose_near
from jsonschema import Draft202012Validator, ValidationError
from protocol45 import contains
from shared45 import MODELS, MODES, R, digest, rows, save

from robot_agent_brain.v4.placement import VisualPlacementPlanner
from robot_agent_brain.v4.vision import (
    AXIS,
    BOX,
    NUMBER,
    RealVisionProvider,
    array,
    mark,
    obj,
)

ROOT = R / "visual_placement"
PROMPT = """你是单物体放置选点器。根据原图、编号图、对象表与原话，选一个满足约束的可见空位。第一张原图，第二张编号图。归一化坐标 0 到 1000，左上为原点，右下为最大值。只为本次观测建议点，不执行动作。不要选被占位置。若给了固定源和支撑面必须严格使用，不能用别的物体代替。注意左右、前后、边角、层数和分格。前沿靠画面下方，后沿靠上。层号按用户指定的起算方向。需要时 surface_bbox 是点所在的可用子区域，必须位于目标框内，不能重复整个目标框。near_reference 是相邻的参照物，不是支撑面，空位应选在其旁边而非其内部。若没有满足要求的可见位置，返回空 placements。只写紧凑 JSON。"""


def payload_image(im):
    im = im.copy()
    im.thumbnail((896, 896))
    buf = BytesIO()
    im.save(buf, format="PNG")
    return {
        "type": "image_url",
        "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        },
    }


def point_request(stimulus, table, images, correction=None):
    fixed = stimulus["binding"]
    fields = {
        "item_id": NUMBER,
        "support_id": NUMBER,
        "point_xy": array(AXIS, minItems=2, maxItems=2),
    }
    if fixed:
        fields.update(
            item_id={"const": fixed["item"]}, support_id={"const": fixed["target"]}
        )
        if fixed.get("layer"):
            fields["layer"] = {"const": fixed["layer"]}
        if "layer" in fields or table[fixed["target"]].get("support") in (
            "multiple_surfaces",
            "compartments",
            "region_required",
        ):
            fields["surface_bbox"] = BOX
    else:
        fields["surface_bbox"] = BOX
    schema = obj({"placements": array(obj(fields, *fields), maxItems=1)}, "placements")
    query = dict(**stimulus)
    if correction:
        query["correction"] = correction
    parts = [
        {
            "type": "text",
            "text": json.dumps(query, ensure_ascii=False, separators=(",", ":")),
        }
    ]
    body = {
        "model": "v45-27b",
        "temperature": 0,
        "seed": 42,
        "stream": False,
        "max_tokens": 200,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": parts},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "xy", "strict": True, "schema": schema},
        },
    }
    parts.extend(images)
    return body, schema


def run_one(job):
    key, mode, c, bind = job
    ev = c["modes"][mode]
    p = ROOT / "jobs" / key
    if (p / "manifest.json").exists():
        return
    p.mkdir(exist_ok=True, parents=True)
    obs = input_context(c, mode)
    return select(key, mode, c["id"], c["text"], ev["image"], obs, bind, p)


def select_frame(mode, text, obs, compiled, folder):
    v = compiled["parameters"]
    bind = {
        "item": v["s"],
        "target": v["d"],
        "relation": v["r"],
        "near_reference": compiled["reference_id"],
        "layer": v.get("layer"),
    }
    if compiled["observation_id"] != obs["observation_id"]:
        raise ValueError("preview_frame_mismatch")
    return select("live", mode, "interactive", text, obs["path"], obs, bind, folder)


def select(key, mode, case_id, text, path, obs, bind, p):
    p.mkdir(parents=True, exist_ok=True)
    raw = Path(path).read_bytes()
    if digest(raw) != obs["image_sha256"]:
        raise ValueError("stale_image")
    prov = RealVisionProvider(
        raw, "fixture-rgb" if mode == "sim_truth" else "replay-rgb"
    )
    prov.meta["observation_id"] = obs["observation_id"]
    if obs.get("camera_id") is not None:
        prov.meta["camera_id"] = obs["camera_id"]
    numbered = mark(prov.image, obs["objects"])
    numbered.save(p / "numbered.png")
    save(p / "objects.json", obs)
    table = {o["id"]: o for o in obs["objects"]}
    planner = VisualPlacementPlanner(None, p, prov, obs, numbered)
    stimulus = {
        "instruction": text,
        "binding": bind,
        "objects": [
            {k: v for k, v in row.items() if k != "entity_id"} for row in obs["objects"]
        ],
        "observation_id": obs["observation_id"],
    }
    images = [payload_image(prov.image), payload_image(numbered)]
    correction = None
    result = dict(
        id=case_id,
        mode=mode,
        executed=False,
        dispatchable=False,
        **prov.meta,
        binding=bind,
        original=path,
        calls=[],
        valid=False,
    )
    for attempt in range(2):
        body, schema = point_request(stimulus, table, images, correction)
        started = time.perf_counter()
        try:
            with httpx.Client(trust_env=False, timeout=105) as h:
                res = h.post("http://127.0.0.1:8157/v1/chat/completions", json=body)
            ms = 1000 * (time.perf_counter() - started)
            body["messages"][1]["content"] = body["messages"][1]["content"][:1]
            save(
                p / f"call-{attempt}.json",
                {"request": body, "response": res.json(), "wall_ms": ms},
            )
            res.raise_for_status()
            choice = res.json()["choices"][0]
            result["calls"].append({"ms": ms, "usage": res.json().get("usage")})
            if choice["finish_reason"] != "stop":
                raise ValueError("incomplete_point")
            value = json.loads(choice["message"]["content"])
            Draft202012Validator(schema).validate(value)
            pts = value["placements"]
            if not pts:
                raise ValueError("no_visible_position")
            pt = pts[0]
            if (
                pt["item_id"] not in table
                or pt["support_id"] not in table
                or pt["item_id"] == pt["support_id"]
            ):
                raise ValueError("unbound_point")
            op = {"item": pt["item_id"], "target": pt["support_id"]}
            if bind and bind.get("layer"):
                op["layer"] = bind["layer"]
            place = {"target": op["target"]}
            members = [(op, place)]
            planner.verify(pts, members)
            if bind and bind.get("near_reference"):
                b = table[bind["near_reference"]]["bbox_2d"]
                x, y = pt["point_xy"]
                if contains(b, [x, y]) or max(
                    b[0] - x, x - b[2], b[1] - y, y - b[3]
                ) > max(95, (b[2] - b[0]), (b[3] - b[1])):
                    raise ValueError("not_adjacent")
            planner.attach("position-1", members, pts)
            planner.save()
            result.update(valid=True, place=place, point=pt)
            break
        except (ValueError, ValidationError) as ex:
            error = str(ex)[:200]
            result.setdefault("rejected", []).append(error)
            if error == "no_visible_position":
                break
            correction = error
        except httpx.HTTPError as ex:
            result["technical"] = str(ex)[:200]
            break
    save(p / "manifest.json", result)
    print(key, case_id, mode, result["valid"], len(result["calls"]), flush=True)
    return result


def jobs():
    case = {c["id"]: c for c in rows("eval")}
    unique = {}
    index = {}
    covered = set()
    for mdl in MODELS:
        for row in load(mdl, "eval"):
            if row["head"] == "oracle" or not row.get("accepted"):
                continue
            k = row["id"]
            m = row["mode"]
            c = case[k]
            p = row["preview"]
            if not p["requires_point"]:
                continue
            key = f"{mdl}/{row['head']}/{m}/{k}"
            args = row["args"]
            if m == "sim_truth" and args.get("r") == "near":
                geom = choose_near(c["modes"][m]["scene_path"], args["s"], args["d"])
                if geom:
                    index[key] = {"geometry": geom}
                    continue
            v = p["parameters"]
            bind = {
                "item": v["s"],
                "target": v["d"],
                "relation": v["r"],
                "near_reference": p["reference_id"],
                "layer": v.get("layer"),
            }
            tag = digest([c["text"], m, row["obs_id"], bind])[:22]
            unique[tag] = (tag, m, c, bind)
            covered.add((m, k))
            index[key] = {"key": tag}
    # Separate diagnostic when no light path requested a point. Never feed the correct IDs.
    for m in MODES:
        for k, c in case.items():
            if (
                c["category"] not in ("region", "compartment", "shelf", "edge")
                or (m, k) in covered
            ):
                continue
            tag = digest([c["text"], m, "direct-diagnostic"])[:22]
            unique[tag] = (tag, m, c, None)
            index["diagnostic/" + m + "/" + k] = {"key": tag}
    save(ROOT / "index.json", index)
    return sorted(
        unique.values(),
        key=lambda job: (
            job[2]["category"] not in ("shelf", "compartment", "region", "edge"),
            job[1],
            job[2]["id"],
        ),
    )


if __name__ == "__main__":
    q = jobs()
    print(len(q), "point jobs", flush=True)
    if "list" not in sys.argv:
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(run_one, q))
