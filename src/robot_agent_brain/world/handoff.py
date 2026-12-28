"""Public, task-only preview contract. The controller gets observations via world reads."""

from jsonschema import Draft202012Validator

from ..v4.catalog import TaskSkillCatalog
from ..v4.vision import AXIS, NUMBER, TEXT, array, obj

SELECT = {"enum": ["unique", "specific", "any_matching", "previous_location", "held"]}
INTENT = obj(
    {
        "name": TEXT,
        "selection": SELECT,
        "constraint": TEXT,
        "canonical_name": TEXT,
        "direction": TEXT,
        "color": TEXT,
        "layer": NUMBER,
        "open_state": TEXT,
        "different_from": TEXT,
    },
    "name",
    "selection",
)

POINT = obj(
    {
        "item_id": NUMBER,
        "support_id": NUMBER,
        "point_xy": array(AXIS, minItems=2, maxItems=2),
        "pixel_xy": array({"type": "integer", "minimum": 0}, minItems=2, maxItems=2),
        "observation_id": TEXT,
        "camera_id": {"type": "integer", "minimum": 0},
        "image_size": array(NUMBER, minItems=2, maxItems=2),
        "coordinate_system": {"const": "image_normalized_1000"},
        "source": TEXT,
        "image_sha256": TEXT,
    },
    "item_id",
    "support_id",
    "point_xy",
    "pixel_xy",
    "image_sha256",
    "image_size",
    "observation_id",
    "camera_id",
    "coordinate_system",
)
DISTANCE = {"type": "number", "minimum": 0}


def _role(**fields):
    schema = obj(
        dict(
            entity_id={"anyOf": [NUMBER, {"type": "null"}]},
            target_semantics=INTENT,
            needs_localization={"const": True},
            **fields,
        ),
        "entity_id",
    )
    schema["if"] = {"properties": {"entity_id": {"type": "null"}}}
    schema["then"] = {"required": ["target_semantics", "needs_localization"]}
    return schema


def _place(source=False):
    other = {"source": _role()} if source else {}
    direct = _role(
        placement_mode={"const": "relation"},
        relation={"enum": ["left", "right", "front", "behind", "inside", "on"]},
        distance_m=DISTANCE,
        **other,
    )
    direct["required"].extend(["placement_mode", "relation", *other])
    visual = _role(
        placement_mode={"const": "visual"},
        group_id=TEXT,
        reference_id=NUMBER,
        description=TEXT,
        needs_placement={"type": "boolean"},
        placement_2d=POINT,
        **other,
    )
    visual["required"].extend(
        ["placement_mode", "description", "needs_placement", *other]
    )
    visual["oneOf"] = [
        {
            "properties": {"needs_placement": {"const": True}},
            "not": {"required": ["placement_2d"]},
        },
        {
            "properties": {"needs_placement": {"const": False}},
            "required": ["placement_2d"],
        },
    ]
    return {"oneOf": [direct, visual]}


def _parameters(effect):
    if effect == "transfer":
        return obj({"PickUp": _role(), "PlaceOn": _place()}, "PickUp", "PlaceOn")
    if effect == "release":
        return _place(source=True)
    if effect in {"open", "close"}:
        role = _role(
            layer=NUMBER,
            distance_m=DISTANCE,
            angle_deg={"type": "number", "exclusiveMinimum": 0, "maximum": 360},
        )
        role["not"] = {"required": ["distance_m", "angle_deg"]}
        return role
    if effect == "acquire":
        return _role()
    if effect in {"cooperate", "pour", "handover"}:
        return obj({"source": _role(), "target": _role()}, "source", "target")
    raise ValueError("unknown_world_effect")


def _command(skill):
    return obj(
        {
            "command_id": TEXT,
            "skill_name": {"const": skill.name},
            "arm": {"enum": ["arm1", "arm2"]},
            "parameters": _parameters(skill.effect),
            "depends_on": array(TEXT, uniqueItems=True),
        },
        "command_id",
        "skill_name",
        "arm",
        "parameters",
        "depends_on",
    )


HANDOFF_SCHEMA = obj(
    {
        "schema_version": {"const": "world_task/1"},
        "request_id": TEXT,
        "world_id": TEXT,
        "world_revision": {"type": "integer", "minimum": 0},
        "robot_id": TEXT,
        "task_key": TEXT,
        "observation_revision": NUMBER,
        "commands": array(
            {"oneOf": [_command(s) for s in TaskSkillCatalog.entries]}, minItems=1
        ),
        "status": {"enum": ["ready", "review_required"]},
        "executed": {"const": False},
        "dispatchable": {"const": False},
    },
    "schema_version",
    "request_id",
    "world_id",
    "world_revision",
    "robot_id",
    "commands",
    "status",
    "executed",
    "dispatchable",
)
HANDOFF_SCHEMA.update(
    {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "dependentRequired": {
            "task_key": ["observation_revision"],
            "observation_revision": ["task_key"],
        },
    }
)
_VALIDATOR = Draft202012Validator(HANDOFF_SCHEMA)


def validate_handoff(data):
    _VALIDATOR.validate(data)
    seen = set()
    for command in data["commands"]:
        cid = command["command_id"]
        if cid in seen or not set(command["depends_on"]).issubset(seen):
            raise ValueError("invalid_command_dependencies")
        seen.add(cid)
