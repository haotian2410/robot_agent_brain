"""Review-only contract and offline checks. This schema is never fed to a command decoder."""

from pathlib import Path

from jsonschema import Draft202012Validator
from shared45 import digest, read

from grounding.review.points import point
from grounding.review.runner import SCHEMA


def record(fields, *, optional=()):
    return {
        "type": "object",
        "properties": fields,
        "required": [k for k in fields if k not in optional],
        "additionalProperties": False,
    }


def nullable(spec):
    return {"anyOf": [spec, {"type": "null"}]}


def pair(spec):
    return {"type": "array", "minItems": 2, "maxItems": 2, "items": spec}


TEXT = {"type": "string", "minLength": 1}
ID = {"type": "integer", "minimum": 1}
HASH = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
POINT = record(
    {
        "point_xy": pair({"type": "number", "minimum": 0, "maximum": 1000}),
        "pixel_xy": pair({"type": "integer", "minimum": 0}),
        "coordinate_system": {"const": "image_normalized_1000"},
        "source": {"enum": ["detected_center", "vlm_estimate"]},
    }
)
SEM = record(
    {
        "name": TEXT,
        "canonical_name": TEXT,
        "color": TEXT,
        "layer": ID,
        "selection": {"enum": ["left", "right", "behind", "front"]},
        "open_state": {"enum": ["open", "closed"]},
    },
    optional={"canonical_name", "color", "layer", "selection", "open_state"},
)
ROLE = {
    "target": nullable(ID),
    "entity_id": nullable(ID),
    "binding_status": {"enum": ["observed", "estimated", "unresolved"]},
    "target_2d": nullable(POINT),
    "needs_localization": {"type": "boolean"},
    "target_semantics": SEM,
    "reason": nullable(TEXT),
}
RELEASE = {
    "relation": {"enum": ["on", "inside", "left", "right", "front", "behind", "near"]},
    "placement_mode": {"enum": ["relation", "visual"]},
    "placement_2d": nullable(POINT),
    "needs_placement": {"type": "boolean"},
    "support_id": nullable(ID),
    "placement_description": TEXT,
}


def role(place=False):
    fields = ROLE | RELEASE if place else ROLE
    obj = record(fields, optional=("support_id", "placement_description"))
    if place:
        # Different instance of the same class. Never use an ordinal as identity.
        obj["properties"]["target_semantics"] = {
            **SEM,
            "properties": {**SEM["properties"], "different_from": {"const": "source"}},
        }
    rules = []
    for kind in ("observed", "estimated", "unresolved"):
        seen = kind == "observed"
        identity = ID if seen else {"type": "null"}
        tip = (
            {"type": "null"}
            if kind == "unresolved"
            else {
                "type": "object",
                "properties": {
                    "source": {"const": "detected_center" if seen else "vlm_estimate"}
                },
            }
        )
        rules.append(
            {
                "properties": {
                    "binding_status": {"const": kind},
                    "target": identity,
                    "entity_id": identity,
                    "needs_localization": {"const": not seen},
                    "target_2d": tip,
                    "reason": {"type": "null"} if seen else TEXT,
                }
            }
        )
    obj["oneOf"] = rules
    if place:
        obj["allOf"] = [
            {
                "if": {"properties": {"placement_mode": {"const": "relation"}}},
                "then": {
                    "properties": {
                        "placement_2d": {"type": "null"},
                        "needs_placement": {"const": False},
                        "placement_description": False,
                        "support_id": False,
                    }
                },
                "else": {
                    "required": ["support_id", "placement_description"],
                    "if": {"properties": {"placement_2d": {"type": "null"}}},
                    "then": {"properties": {"needs_placement": {"const": True}}},
                    "else": {
                        "properties": {
                            "needs_placement": {"const": False},
                            "placement_2d": {
                                "properties": {"source": {"const": "vlm_estimate"}}
                            },
                        }
                    },
                },
            }
        ]
    return obj


def skill(pair_task):
    task = (
        {"const": "PickAndPlace"}
        if pair_task
        else {"enum": ["PickUp", "Open", "Close"]}
    )
    args = (
        record(
            {"PickUp": {"$ref": "#/$defs/target"}, "PlaceOn": {"$ref": "#/$defs/place"}}
        )
        if pair_task
        else {"$ref": "#/$defs/target"}
    )
    return record(
        {
            "skill_name": task,
            "arm": {"enum": ["arm1", "arm2"]},
            "command_id": {"const": "1"},
            "depends_on": {"const": []},
            "parameters": args,
        }
    )


SCHEMA_DOC = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Visual Task for review only",
    "$defs": {"target": role(), "place": role(True)},
    **record(
        {
            "schema_version": {"const": SCHEMA},
            "status": {"const": "review_required"},
            "request_id": TEXT,
            "runtime_mode": {"enum": ["real", "sim_vision"]},
            "requires_control_review": {"const": True},
            "dispatchable": {"const": False},
            "executed": {"const": False},
            "task_description": TEXT,
            "fingerprint": HASH,
            "observation": record(
                {
                    "observation_id": TEXT,
                    "version": ID,
                    "camera_id": {"anyOf": [TEXT, {"type": "integer"}]},
                    "path": TEXT,
                    "image_sha256": HASH,
                    "image_size": pair(ID),
                }
            ),
            "commands": {
                "type": "array",
                "minItems": 1,
                "maxItems": 1,
                "items": {"oneOf": [skill(True), skill(False)]},
            },
        }
    ),
}
CHECK = Draft202012Validator(SCHEMA_DOC)


def check_file(path):
    task = read(path)
    CHECK.validate(task)
    meta = task["observation"]
    obj = read(path.with_name("objects.json"))
    assert (
        obj["observation"] == meta
        and digest(Path(meta["path"]).read_bytes()) == meta["image_sha256"]
    )
    table = {o["id"]: o for o in obj["objects"]}
    assert len(table) == len(obj["objects"])
    entry = task["commands"][0]
    params = entry["parameters"]
    parts = params.values() if entry["skill_name"] == "PickAndPlace" else (params,)
    for part in parts:
        if part["target"] is not None:
            assert table[part["target"]]["entity_id"] == part["entity_id"]
        if part.get("support_id") is not None:
            assert part["support_id"] in table
        for k in ("target_2d", "placement_2d"):
            tip = part.get(k)
            if tip is not None:
                assert point(tip["point_xy"], meta["image_size"], tip["source"]) == tip
    return task
