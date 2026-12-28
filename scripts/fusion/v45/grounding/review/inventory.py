"""Only valid detections can become graph entities. Keep other names frame-local."""

import json
from time import time_ns

from jsonschema import Draft202012Validator, ValidationError
from shared45 import digest, read
from transfer.photos import NEW, observe

from grounding.names import object_words
from grounding.review.points import center_point
from robot_agent_brain.models.fusion_router import _unique_fields

DETECTION = Draft202012Validator(NEW)


def last_inventory(folder, sha):
    """Salvage a malformed final box only from a complete, same-image response."""
    if read(folder / "request.json")["image_sha256"] != sha:
        raise ValueError("foreign_inventory")
    raw = read(folder / "call-1.json")["response"]
    choice = raw["choices"][0]
    if raw["model"] != "v45-27b" or choice["finish_reason"] != "stop":
        raise ValueError("invalid_inventory_source")
    data = json.loads(choice["message"]["content"], object_pairs_hook=_unique_fields)
    if (
        set(data) != {"objects"}
        or not isinstance(data["objects"], list)
        or len(data["objects"]) > 38
    ):
        raise ValueError("invalid_inventory_shape")
    rows = []
    for row in data["objects"]:
        if not isinstance(row, dict):
            continue
        errors = list(DETECTION.iter_errors(row))
        if any(
            not (
                e.path
                and e.path[0] in {"bbox_2d", "surfaces"}
                or e.validator == "required"
                and "bbox_2d" in e.message
            )
            for e in errors
        ):
            continue
        x = {
            **row,
            "kind": row["kind"].strip().lower(),
            "color": row["color"].strip().lower(),
        }
        if "surfaces" in x:
            x["surfaces"] = (
                [
                    s
                    for s in x["surfaces"]
                    if isinstance(s, dict) and center_point(s, (1, 1))
                ]
                if isinstance(x["surfaces"], list)
                else []
            )
        rows.append(x)
    return rows


def collect(path, local, parent):
    folder = parent / digest([time_ns(), local])
    try:
        return observe(path, folder, local=local)
    except (ValueError, ValidationError) as exc:
        if str(exc) != "invalid_box" and not isinstance(exc, ValidationError):
            raise
        return last_inventory(folder, digest(path.read_bytes()))


def separate(rows):
    valid = []
    weak = set()
    for item in rows:
        if center_point(item, (1, 1)) is not None:
            valid.append(item)
        elif item.get("kind"):
            weak.update(object_words(item))
    return valid, sorted(weak)
