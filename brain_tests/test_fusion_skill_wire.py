"""The draft wire schema and the single-arm command whitelist must agree."""
from types import SimpleNamespace

from jsonschema import Draft202012Validator
import pytest

from robot_agent_brain.contracts.commands_atomic import (
    AtomicCommandDraft, AtomicCommandsFile, AtomicSkillName, PARAMETER_TYPES,
)
from robot_agent_brain.models.qwen_http import QwenHTTPProvider


def test_wire_links_each_skill_to_its_real_parameters_and_preserves_export():
    control = AtomicCommandsFile.model_json_schema()
    normal = AtomicCommandDraft.model_json_schema()
    schema = AtomicCommandDraft.single_arm_schema()
    Draft202012Validator.check_schema(schema)
    branches = schema["$defs"]["AtomicCommand"]["anyOf"]
    assert {b["properties"]["skill_name"]["const"]: b["properties"]["parameters"]["$ref"]
            for b in branches} == {skill.value: f"#/$defs/{PARAMETER_TYPES[skill].__name__}"
                                    for skill in AtomicSkillName}
    assert AtomicCommandDraft.model_json_schema() == normal
    assert AtomicCommandsFile.model_json_schema() == control


@pytest.mark.parametrize("skill,parameters,allowed", [
    ("pick", {"target": 12}, True),
    ("lift_up", {}, True),
    ("lift_up", {"target": 12}, False),
    ("approach", {}, False),
    ("pick", {"distance": 0.1}, False),
    ("push", {"target": 12}, False),
    ("put", {"target": 12}, True),
    ("unknown", {"target": 12}, False),
])
def test_envelope_and_parameters_are_constrained_before_generating(skill, parameters, allowed):
    validator = Draft202012Validator(AtomicCommandDraft.single_arm_schema())
    command = {"command_id": "1", "skill_name": skill, "parameters": parameters}
    assert not validator.is_valid([command])
    assert not validator.is_valid({"commands": []})
    assert not validator.is_valid({"commands": [{**command, "arm": "single"}]})
    assert validator.is_valid({"commands": [command]}) is allowed
    if allowed:
        assert AtomicCommandDraft.model_validate({"commands": [command]}).commands[0].skill_name == skill


@pytest.mark.parametrize("fusion,mode", [(False,"json_schema"),(True,"json_schema"),(True,"json_object")])
def test_planner_does_not_override_explicit_or_legacy_response_format(fusion, mode):
    provider = QwenHTTPProvider("http://localhost/v1", "test", skill_planning_response_format=mode,
                                fusion_router_url="http://localhost:8100/v1" if fusion else None)
    req = provider.build_atomic_planning_request(SimpleNamespace(operations=[{}], model_dump=lambda **k: {}))
    assert req.response_format == mode
    assert ("anyOf" in req.schema["$defs"]["AtomicCommand"]) is (fusion and mode=="json_schema")
