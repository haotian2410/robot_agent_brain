"""A correction is checked against its owner, not all tokens."""
from types import SimpleNamespace as Obj

import pytest
from jsonschema import Draft202012Validator
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.models.failure_context import (
    FailureContextRequest, expand_revision, failure_context_wire_schema,
)
from robot_agent_brain.semantics.recovery_frame import validate_reinterpreted_step
from test_fusion_step_amendment import task
from test_layout_transaction import setup as grid


def answer(role, field, value, quote):
    return dict(decision="revise_task", resolved_instruction="Revised task", amendments=[
        dict(subject_role=role, field=field, value=value, evidence=dict(source="current_user_text", text=quote))
    ])


def review(turn, role, field, value):
    validate_reinterpreted_step(turn, {"accepted_amendments": answer(role, field, value, "x")["amendments"]})


def test_recovery_places_the_live_request_after_all_historical_instructions(monkeypatch):
    import json
    from robot_agent_brain.models.failure_context import FailureContextRequest
    from robot_agent_brain.models.qwen_http import QwenHTTPProvider
    provider = QwenHTTPProvider("http://127.0.0.1:8080/v1", "test",
                                fusion_router_url="http://127.0.0.1:8101/v1")
    request = FailureContextRequest(root_failure_turn_id="web-1", current_user_text="Pick up the other one",
                                    latest_task_draft={"current_goal": "Put the item away", "unresolved": True})

    def decide(stage, prompt, content, schema, parse, **kw):
        payload = json.loads(content)
        assert stage == "failure_context" and list(payload)[-1] == "current_user_text"
        assert payload["latest_task_draft"] == request.latest_task_draft
        assert payload["current_user_text"] == request.current_user_text
        return parse({"decision": "new_task"})

    monkeypatch.setattr(provider, "_call", decide)
    output = provider.recover_failure(request)
    assert not output.amendments
    assert output.resolved_instruction == request.current_user_text


def test_layout_quantity_belongs_to_group_not_individual_placeholders():
    _, spec, _ = grid()
    turn = BrainTurn(status="accepted", turn_kind="scene_layout",
                     instruction="Use six apples", arrangement_spec=spec)
    assert spec.items.assets[0].count == 1 and not spec.members
    review(turn, "member", "quantity", 6)
    review(turn, "target", "target", "apple")
    review(turn, "member", "distance", .12)
    for role, field, value in [("source", "quantity", 1), ("destination", "quantity", 6),
                                ("member", "target", "pear"), ("member", "distance", .17)]:
        with pytest.raises(ValueError, match="condition_lost"):
            review(turn, role, field, value)


def test_colors_cannot_leak_between_source_and_destination():
    turn = task()
    turn.task_intent.entities[1].color = "red"
    review(turn, "source", "color", "蓝色")
    review(turn, "destination", "color", "red")
    for role, wrong in [("source", "red"), ("destination", "blue")]:
        with pytest.raises(ValueError, match="condition_lost:color"):
            review(turn, role, "color", wrong)


@pytest.mark.parametrize("phrase", ["五厘米", "5 cm", "50 millimetres", "five centimeters"])
def test_revision_uses_a_quoted_length_not_a_second_unit_prediction(phrase):
    request = FailureContextRequest(root_failure_turn_id="t", current_user_text=phrase)
    schema = Draft202012Validator(failure_context_wire_schema(fusion=True, current_text=phrase))
    raw = answer("destination", "distance", phrase, phrase)
    assert schema.is_valid(raw)
    assert not schema.is_valid(answer("destination", "distance", "9 m", phrase))
    assert expand_revision(raw, request).amendments[0].value == pytest.approx(.05)
    assert raw["amendments"][0]["value"] == phrase
    op = Obj(source="a", destination="b", distance_m=.2,
             placement_target=Obj(offset=Obj(measurement=Obj(metres=.05))))
    turn = Obj(task_intent=Obj(operations=[op], entities=[], spatial_relations=[]))
    review(turn, "destination", "distance", .05)
    with pytest.raises(ValueError, match="condition_lost:distance"):
        review(turn, "destination", "distance", .2)


def test_no_untyped_arbitrary_object_in_a_new_revision():
    schema = Draft202012Validator(failure_context_wire_schema(fusion=True, current_text="four"))
    assert schema.is_valid(answer("member", "quantity", 4, "four"))
    for field, value in [("quantity", "four"), ("quantity", True), ("quantity", -3),
                         ("selection", "the other object"), ("selection", "a red one"),
                         ("target", {}), ("color", 1), ("distance", "5 cm")]:
        assert not schema.is_valid(answer("member", field, value, "four"))


@pytest.mark.parametrize("phrase,valid,invalid", [
    ("The leftmost one", {"reference": None, "relation": "leftmost"}, ["all", 8]),
    ("编号8", 8, [7, "all"]),
    ("两个都要", "all", [2]),
    ("Both of them.", "all", [2]),
])
def test_revision_shares_the_utterance_reference_scope_with_u(phrase, valid, invalid):
    schema = Draft202012Validator(failure_context_wire_schema(fusion=True, current_text=phrase))
    assert schema.is_valid(answer("source", "selection", valid, phrase))
    for value in invalid:
        assert not schema.is_valid(answer("source", "selection", value, phrase))


@pytest.mark.parametrize("phrase,ref", [("在长方形托盘左边的", "长方形托盘"),
                                        ("To the left of the dark green rack.", "dark green rack")])
def test_relative_rank_can_only_quote_a_participant_from_this_reply(phrase, ref):
    schema = Draft202012Validator(failure_context_wire_schema(fusion=True, current_text=phrase))
    request = FailureContextRequest(root_failure_turn_id="x", current_user_text=phrase)
    raw = answer("target", "selection", {"reference": ref, "relation": "left_of"}, phrase)
    assert schema.is_valid(raw)
    assert expand_revision(raw, request).amendments[0].value["reference"] == ref
    raw["amendments"][0]["value"]["reference"] = "table"
    assert not schema.is_valid(raw)
    with pytest.raises(ValueError, match="wire_invalid"):
        expand_revision(raw, request)
    # A long message never builds an unbounded grammar or bypasses extraction.
    long = FailureContextRequest(root_failure_turn_id="x", current_user_text=phrase * 50)
    with pytest.raises(ValueError, match="reference_not_in_answer"):
        expand_revision(raw, long)


@pytest.mark.parametrize("invalid", [8, "all", {"reference":"table", "relation":"left"}])
def test_json_only_backend_cannot_grant_a_different_revision(invalid):
    phrase = "最左边的"
    request = FailureContextRequest(root_failure_turn_id="x", current_user_text=phrase)
    with pytest.raises(ValueError, match="wire_invalid"):
        expand_revision(answer("target", "selection", invalid, phrase), request)
