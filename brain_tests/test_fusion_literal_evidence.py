"""One set of permissions per request. The model assigns them to roles."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

import pytest

from robot_agent_brain.models import literal_evidence
from robot_agent_brain.models.task_understanding import TaskUnderstandingRequest
from robot_agent_brain.semantics import attribute_evidence

from test_fusion_evidence import creation, known
from test_fusion_router import provider
from robot_agent_brain.models import request_schema
from robot_agent_brain.models.fusion_roles import VERSION


def test_quantity_and_color_are_compiled_once_including_technical_retry(monkeypatch):
    calls = Counter()
    def count(module, name):
        original = getattr(module, name)
        def tracker(*args, **kwargs):
            calls[name] += 1
            return original(*args, **kwargs)
        monkeypatch.setattr(module, name, tracker)
    count(literal_evidence, "_cardinal_literals")
    count(attribute_evidence, "color_choices")
    count(request_schema, "explicit_scene_ids")
    count(request_schema, "explicit_exclusion_ids")
    p, requests = provider(creation(color="blue"), creation(count=3, color="blue"))
    msg = TaskUnderstandingRequest(route_hint="scene_edit", instruction="Add three blue bananas",
                                   asset_catalog=known())
    task = p.understand_turn(msg)
    assert len(requests) == 2
    assert task.scene_edit.entities[0].count == 3
    assert calls == {"_cardinal_literals": 1, "color_choices": 1,
                     "explicit_scene_ids": 1, "explicit_exclusion_ids": 1}
    assert requests[0]["response_format"] == requests[1]["response_format"]


@pytest.mark.parametrize("phrase", ["把刚换好的那件往前挪2 cm", "把上轮挑中的往前挪2 cm",
                                  "Move the item we just selected forward 2 cm"])
def test_temporal_reference_does_not_depend_on_the_previous_verb(phrase):
    q,calls = provider({"v":VERSION,"s":"accepted","k":"scene_edit","se":{
        "o":[{"op":"translate","t":{"fh":"r1"},"di":"front","me":"2 cm"}]}})
    req=TaskUnderstandingRequest(route_hint="scene_edit", instruction=phrase,asset_catalog=known(),
        scene_context={"focus":{"opaque":{"ids":[57],"names":["mug"],"current":True}}})
    turn=q.understand_turn(req)
    assert len(calls)==1
    assert turn.scene_edit.entities[0].scene_object_ids == [57]


def test_complement_does_not_implicitly_authorise_the_subject_of_the_previous_step():
    from jsonschema import Draft202012Validator
    import json
    from robot_agent_brain.models.qwen_http import QwenProviderError
    q,_=provider()
    scope = {"f":{"ids":[7], "names":["banana"],"current":True,"step_result":True}}
    req = TaskUnderstandingRequest(route_hint="scene_edit",instruction="Move the other bananas forward 2 cm",
        asset_catalog=known(),scene_context={"focus":scope,"except_focus":{"excluded_counts":{"banana":1}}})
    stage=q.build_understanding_request(req)
    body=json.loads(stage.content)
    assert "focus" not in body["scene_context"] and "remaining" in body["candidate_scopes"]
    op={"op":"translate","di":"front","me":"2 cm","t":{"fh":"r1"}}
    value={"v":VERSION,"s":"accepted","k":"scene_edit","se":{"o":[op]}}
    assert not Draft202012Validator(stage.schema).is_valid(value)
    with pytest.raises(QwenProviderError,match="unauthorized"):
        request_schema.validate_reference_authority(
            {"scene_edit":{"entities":[{"entity_id":"s","focus_handle":"f"}]}},req.instruction,
            focus=scope,whole_edits=True,grant=stage.literals.references)
    # A separate explicit pronoun can legitimately coexist with a complement.
    explicit=literal_evidence.ClauseLiterals("Put it next to the other one.",complement=True)
    assert explicit.references.available(scope)==scope


def test_typed_evidence_is_request_local_and_not_part_of_the_wire():
    p, _ = provider()
    key = "secret-identity"
    req = TaskUnderstandingRequest(route_hint="robot_task",instruction="Use the left hand to open the cabinet 12 cm",
        scene_context={"objects":[dict(name=key)]},asset_catalog=known())
    a = p.build_understanding_request(req)
    b = p.build_understanding_request(req.model_copy(update={"instruction":"Pick up two bottles"}))
    assert a.literals.actors == ("left",)
    assert a.literals.lengths == ("12 cm",) and not a.literals.pools
    assert b.literals.single_count == 2 and not b.literals.actors
    wire = str(a.payload("test"))
    assert key not in wire and "ClauseLiterals" not in wire and "12 cm" in wire
    assert replace(a, prompt="new prompt").literals is a.literals
    assert a.literals is not b.literals


@pytest.mark.parametrize("domain", ["scene_query","scene_edit"])
def test_color_evidence_shares_alias_symbol_with_grammar_and_does_not_expand_it(monkeypatch, domain):
    def forbidden(*args,**kwargs):
        raise AssertionError("attempted a second OLS scan")
    monkeypatch.setattr(attribute_evidence, "noun_colors", forbidden)
    req = TaskUnderstandingRequest(route_hint=domain, instruction="桌上的红色书写工具",
        scene_context={"reference_names": {"names":{"书写工具":["writing_tools"]},
                                         "groups":{"writing_tools":["marker","pencil"]}}})
    roles = [SimpleNamespace(entity_id="a",semantic_name="writing_tools",color=None),
             SimpleNamespace(entity_id="b",semantic_name="marker",color="red")]
    payload = SimpleNamespace(entities=roles)
    assert attribute_evidence.verify_attributes(payload, req)=="task_understanding_attribute_unbound"
    roles[0].color = "red"
    assert attribute_evidence.verify_attributes(payload, req) is None
    assert roles[0].semantic_name == "writing_tools"
