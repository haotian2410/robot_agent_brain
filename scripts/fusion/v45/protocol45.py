"""Task-only experiment, shared deterministic checks. No control client exists here."""

import math
from copy import deepcopy
from pathlib import Path

from shared45 import R, digest, read

from robot_agent_brain.v4.light import normalize
from robot_agent_brain.v4.vision import compile_preview


def observation(mode, ev):
    """Only RGB-derived objects are admissible for the two camera branches."""
    path = ev.get("image")
    if not path:
        raise ValueError("photo_missing")
    sha = digest(Path(path).read_bytes())
    if mode == "sim_truth":
        return {
            "objects": deepcopy(ev["objects"]),
            "image_sha256": sha,
            "observation_id": "truth-" + digest([sha, ev["objects"]])[:20],
            "latency_ms": 0,
        }
    if mode not in ("sim_vision", "real"):
        raise ValueError("bad_mode")
    obs = read(R / "single_task/frames" / sha / "observation.json")
    if obs["image_sha256"] != sha or obs["local"]:
        raise ValueError("stale_frame")
    return obs


def check_hands(obs, hands, n):
    if not hands or hands.get("observation_id") != obs["observation_id"]:
        raise ValueError("hands_unverified")
    if set(hands.get("hands", {})) != {"arm" + str(i + 1) for i in range(n)}:
        raise ValueError("hands_incomplete")
    if any(v is not None for v in hands["hands"].values()):
        raise ValueError("hands_occupied_or_unknown")


def mock_clear(obs, arms):
    return {
        "source": "simulated_empty",
        "observation_id": obs["observation_id"],
        "hands": {f"arm{i + 1}": None for i in range(arms)},
    }


def contains(box, xy):
    return box[0] <= xy[0] <= box[2] and box[1] <= xy[1] <= box[3]


def area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def overlap(a, b):
    return area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


def center(a):
    return [(a[0] + a[2]) / 2, (a[1] + a[3]) / 2]


def near(table, item, ref, geometry):
    """Do not treat an opaque object or vessel as the supporting plane."""
    src = table[item]["bbox_2d"]
    goal = table[ref]["bbox_2d"]
    surfaces = [
        o
        for i, o in table.items()
        if i not in (ref, item)
        and o.get("support") == "surface"
        and contains(o["bbox_2d"], center(goal))
        and area(o["bbox_2d"]) > area(goal) * 2
    ]
    if len(surfaces) != 1:
        raise ValueError("near_support_unconfirmed")
    surface = surfaces[0]
    # Only the overhead geometry branch may infer a free side without another view.
    # A normal visual bbox by itself is never proof of a usable surface.
    if geometry:
        x, y = center(goal)
        w, h = (src[2] - src[0]) / 2, (src[3] - src[1]) / 2
        options = []
        for k, (cx, cy) in [
            ("left", (goal[0] - w - 12, y)),
            ("right", (goal[2] + w + 12, y)),
            ("front", (x, goal[3] + h + 12)),
            ("behind", (x, goal[1] - h - 12)),
        ]:
            b = [cx - w, cy - h, cx + w, cy + h]
            if area(b) <= 0 or overlap(surface["bbox_2d"], b) != area(b):
                continue
            others = [
                o["bbox_2d"]
                for i, o in table.items()
                if i not in (item, surface["id"], ref)
            ]
            if any(overlap(t, b) > 0 for t in others):
                continue
            pad = min(
                b[0] - surface["bbox_2d"][0],
                b[1] - surface["bbox_2d"][1],
                surface["bbox_2d"][2] - b[2],
                surface["bbox_2d"][3] - b[3],
            )
            sep = min([math.dist(center(t), (cx, cy)) for t in others] + [pad])
            if sep > 5:
                options.append((sep, k))
        if options:
            return max(options)[1], surface["id"]
    return None, surface["id"]


def compile_one(task, proposed, obs, arms, text, feedback, *, geometry=False):
    check_hands(obs, feedback, arms)
    vals = deepcopy(proposed)
    if not vals or vals.get("status") == "fallback":
        raise ValueError((vals or {}).get("reason", "abstained"))
    table = {o["id"]: o for o in obs["objects"]}
    if len(table) != len(obs["objects"]) or vals.get("s") not in table:
        raise ValueError("invalid_source")
    if task in ("Open", "Close"):
        src = table[vals["s"]]
        if src.get("open_state") == "unknown":
            raise ValueError("unknown_mechanism")
    ref = None
    if vals.get("r") == "near":
        if vals.get("m") != "relation" or {"desc", "layer"} & set(vals):
            raise ValueError("ambiguous_near")
        ref = vals.get("d")
        if ref not in table or ref == vals["s"]:
            raise ValueError("invalid_reference")
        direction, support = near(table, vals["s"], ref, geometry)
        if direction:
            vals["r"] = direction
        else:
            vals.update(
                r="on",
                m="visual",
                d=support,
                desc="参照物编号 " + str(ref) + " 旁边的空闲承载面，保留邻近关系",
            )
    plan = normalize(vals, task, obs["objects"], arms, text)
    rows, groups, predicted = compile_preview(
        plan, obs["objects"], arms, feedback["hands"]
    )
    if len(rows) != 1:
        raise ValueError("requires_additional_skills")
    return {
        "plan": plan,
        "commands": rows,
        "parameters": vals,
        "reference_id": ref,
        "observation_id": obs["observation_id"],
        "predicted": predicted,
        "requires_point": bool(groups),
        "executed": False,
        "dispatchable": False,
    }


def match_local(o, reference):
    """Evaluation only. Unique 2D association, irrespective of detected category strings."""
    b = o["bbox_2d"]
    candidates = []
    for obj in reference:
        box = obj["bbox_2d"]
        a = overlap(b, box)
        iou = a / max(1, area(b) + area(box) - a)
        if iou >= 0.30 or (
            iou >= 0.18 and contains(box, center(b)) and contains(b, center(box))
        ):
            candidates.append((iou, obj["id"]))
    candidates.sort(reverse=True)
    return (
        candidates[0][1]
        if candidates
        and (len(candidates) == 1 or candidates[0][0] - candidates[1][0] > 0.08)
        else None
    )


def grade(case, mode, obs, params, task):
    """The comparison sees annotations only after candidate output has been sealed."""
    data = case["modes"][mode]
    want = data["expected"]
    if want is None:
        return ["no_evidence"], {}
    if task != case["task"]:
        return ["task"], {}
    if not params or params.get("status") == "fallback":
        return ["abstained"], {}
    detections = obs["objects"]
    mapping = {
        o["id"]: o["id"] if mode == "sim_truth" else match_local(o, data["objects"])
        for o in detections
    }
    decoded = dict(params)
    for k in ("s", "d"):
        if k in decoded:
            decoded[k] = mapping.get(decoded[k])
    errors = []
    for k, expected in want.items():
        if decoded.get(k, "arm1" if k == "arm" else None) != expected:
            errors.append(k)
    if "layer" in decoded and "layer" not in want:
        errors.append("extra_layer")
    if case["task"] in ("Open", "Close") and decoded.get("s") == want.get("s"):
        ref = next(r for r in data["objects"] if r["id"] == want["s"])
        actual = next(r for r in detections if r["id"] == params["s"])
        if ref.get("open_state") != actual.get("open_state"):
            errors.append("open_state")
    return errors, decoded
