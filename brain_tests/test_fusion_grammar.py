"""Independent U grammars have one validation boundary before field expansion."""
from robot_agent_brain.models.fusion_roles import VERSION as ROLE_VERSION
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json

import httpx
import pytest
from jsonschema import Draft202012Validator, ValidationError

from robot_agent_brain.models import understanding_wire as wire
from robot_agent_brain.models.fusion_domains import decode_output, specialize
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from test_fusion_evidence import known
from test_fusion_router import provider, fake


@pytest.mark.parametrize("second_ok", [True, False])
def test_query_truncation_has_one_bounded_recorded_retry_and_no_partial_result(second_ok):
    from robot_agent_brain.models.qwen_http import QwenProviderError
    p, _ = provider()
    p.planner_max_completion_tokens = 4096
    messages = []
    def handler(request):
        messages.append(json.loads(request.content))
        if second_ok and len(messages) == 2:
            return fake({"v":ROLE_VERSION,"k":"scene_query","s":"accepted",
                         "sq":{"qt":"count","t":{"n":"banana","c":"fruit","cl":None,"by":"any"}}})
        return httpx.Response(200, json={"choices": [
            {"finish_reason":"length", "message":{"content":'{"k":"scene_query","sq":'}}]})
    req = TaskUnderstandingRequest(instruction="How many bananas?", asset_catalog=known(),
                                   route_hint="scene_query")
    with httpx.Client(transport=httpx.MockTransport(handler)) as p.client:
        if second_ok:
            assert p.understand_turn(req).scene_query.query_type == "count"
        else:
            with pytest.raises(QwenProviderError, match="model_output_truncated"):
                p.understand_turn(req)
    assert [m["max_completion_tokens"] for m in messages] == [1024,2048]
    assert messages[0]["response_format"] == messages[1]["response_format"]
    assert messages[0]["messages"][-1] == messages[1]["messages"][-1]
    assert p.calls[0]["error_code"] == p.calls[1]["retry_reason"] == "model_output_truncated"


@pytest.mark.parametrize("compact", (True, False))
def test_spatial_landing_is_a_closed_interoperable_vocabulary(compact):
    from robot_agent_brain.models.fusion_domains import robot_request
    from robot_agent_brain.planning.atomic_plan_validator import AtomicPlanValidator
    from robot_agent_brain.contracts.task_intent import PlacementTarget
    req = TaskUnderstandingRequest(instruction="Place the tool in front of the box", route_hint="robot_task")
    _, _, grammar = robot_request(req, compact)
    validator = Draft202012Validator(grammar["$defs"]["PlacementTarget"])
    def accepts(kind, relation, **kwargs):
        fields = dict(kind=kind, reference="e", relation=relation, **kwargs)
        return validator.is_valid({wire.FIELDS[k] if compact else k: v for k, v in fields.items()})
    assert accepts("container_interior", None)
    assert accepts("container_interior", "inside")
    assert accepts("support_surface", "on", region="front_half")
    assert not accepts("relative_object", "inside", region="front_half")
    assert not accepts("container_interior", "front_of")
    for side in ("left_of", "right_of", "front_of", "behind", "above", "below", "near"):
        assert accepts("relative_object", side)
        AtomicPlanValidator._check_placement_relation(
            PlacementTarget(kind="relative_object", relation=side, reference="e"))
    for name in ("nearest", "highest", "in_front_of", "on_the_left_of", "frontmost", "unrecognized"):
        assert not accepts("relative_object", name)


def test_request_data_is_never_cached_or_shared_in_grammar():
    pristine = wire.compact_schema()

    def specialize_label(index):
        fresh = wire.compact_schema()
        assert pristine == fresh
        fresh["anyOf"][0]["required"].clear()
        fresh["$defs"]["TaskEntityWire"]["properties"]["n"]["const"] = str(index)
        a = fresh["$defs"]["ArrangementItems"]["anyOf"][0]["properties"]
        a["custom"] = {"const": index}
        return fresh

    with ThreadPoolExecutor(4) as pool:
        batch = list(pool.map(specialize_label, range(12)))
    assert pristine == wire.compact_schema()
    assert [s["$defs"]["TaskEntityWire"]["properties"]["n"]["const"] for s in batch] == list(map(str,range(12)))


def test_one_closed_grammar_then_canonical_validation(monkeypatch):
    response = {"v":ROLE_VERSION, "k":"scene_query", "s":"accepted",
                "sq":{"qt":"count","t":{"n":"banana","c":"fruit","cl":"blue","by":"any"}}}
    original = Draft202012Validator.validate
    schemas = []
    def capture(self, value, *args, **kwargs):
        if value == response:
            schemas.append(self.schema)
        return original(self, value, *args, **kwargs)
    monkeypatch.setattr(Draft202012Validator, "validate", capture)
    p, calls = provider(response)
    req = TaskUnderstandingRequest(instruction="How many blue bananas?", asset_catalog=known(), route_hint="scene_query")
    assert p.understand_turn(req).scene_query.target == "q"
    assert schemas == [calls[0]["response_format"]["json_schema"]["schema"]]


@pytest.mark.parametrize("route", ["robot_task","scene_edit","scene_layout","scene_query"])
def test_narrowing_keeps_exact_route_and_rejection_contract(route):
    schema, _ = specialize(wire.compact_schema(), route, True)
    val = {"v":"u.compact.v1", "k":route, "s":"clarification_required", "q":"Which?"}
    assert decode_output(route, schema, val, True) == wire.decode(val)
    for invalid in (dict(val, q=""), dict(val, k="robot_config"), dict(val, bogus=False),
                    dict(val, s="accepted"), dict(val, e=[]), dict(val, v=None)):
        with pytest.raises(ValidationError):
            decode_output(route, schema, invalid, True)
    with pytest.raises(ValueError, match="wrong_understanding_domain"):
        decode_output("session_control", schema, val, True)


def test_edit_grammar_forbids_fields_even_with_zero_or_null():
    schema, _ = specialize(wire.compact_schema(), "scene_edit", True)
    val = {"v":"u.compact.v1","k":"scene_edit","s":"accepted",
           "se":{"e":[{"id":"q","n":"banana","c":"fruit"}],"o":[{"op":"add","t":"q"}]}}
    expected = wire.decode(val)
    assert decode_output("scene_edit", schema, val, True) == expected
    for key, field in (("ax",None), ("ad",0), ("ad",90), ("other",False)):
        invalid = deepcopy(val)
        invalid["se"]["o"][0][key] = field
        with pytest.raises(ValidationError):
            decode_output("scene_edit", schema, invalid, True)
        assert key in invalid["se"]["o"][0]
