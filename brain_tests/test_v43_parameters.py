import pytest
from jsonschema import ValidationError

from robot_agent_brain.v4.light import normalize, parameters, unpack


def decode(skill, values):
    objects = [{"id": 71, "name": "x"}, {"id": 12, "name": "y"}]
    if values.get("task") in ("Open", "Close"):
        objects[0]["open"] = [False, values["task"] == "Close"]
    body = parameters("request", skill, objects, 2, "trial", "P2")
    schema = body["response_format"]["json_schema"]["schema"]
    return normalize(unpack(values, skill, schema, "P2"), skill, objects, 2, "request")


@pytest.mark.parametrize("forced", [True, False])
@pytest.mark.parametrize("skill", ["Open", "Close", "PickUp", "PickAndPlace"])
def test_explicit_ir(forced, skill):
    fields = {"status": "ready", "task": skill, "arm": "arm2"}
    if skill in ("Open", "Close"):
        fields.update(target_id=71, layer=2)
    else:
        fields.update(source_id=71)
    if skill == "PickAndPlace":
        fields.update(destination_id=12, relation="inside", placement_mode="relation")
    op = decode(skill if forced else None, fields)["skills"][0]
    assert (op["skill"], op["item"], op["arm"]) == (skill, 71, "arm2")
    if skill == "PickAndPlace":
        assert op["target"] == 12
    if "layer" in fields:
        assert op["layer"] == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"task": "Close", "target_id": 71},
        {"task": "PickUp", "source_id": 71},
        {"task": "Open", "source_id": 71},
        {"task": "Open", "target_id": 111},
    ],
)
def test_no_task_or_instance_substitution(fields):
    with pytest.raises((ValidationError, ValueError)):
        decode("Open", dict(status="ready", arm="arm1", **fields))


def test_no_guess_on_abstention():
    with pytest.raises(ValueError, match="model_abstained"):
        decode(None, {"status": "fallback"})
