"""Being held is a role constraint, not a synonym for a product."""
from copy import deepcopy
from types import SimpleNamespace as Obj

import pytest
from jsonschema import ValidationError

from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.models.fusion_domains import decode_output
from robot_agent_brain.models.fusion_roles import VERSION, parse_turn
from robot_agent_brain.semantics.robot_language_binding import bind_confirmed_hands, bind_language_roles
from test_fusion_roles import grammar, known
from robot_agent_brain.contracts.scene import SceneConfig
from test_component_runtime import object_


def response(noun="cup", ref=True):
    return {"v":VERSION,"s":"accepted","k":"robot_task",
        "e":[{"id":"s","n":{"held":noun} if ref else noun,"c":"object","al":[noun],"ct":1},
             {"id":"d","n":"box","c":"container","al":["box"],"ct":1}],
        "o":[{"op":"pick_and_place","sr":"s","ds":"d",
              "pt":{"ki":"container_interior","rl":"inside"},"dp":[]}]}


def understand(text, raw):
    prior = deepcopy(raw)
    data = decode_output("robot_task", grammar(text).schema, raw, True)
    assert raw == prior
    return parse_turn(data, text, explicit_roles=True)


def bind(turn, actual, states=None):
    world = SceneConfig(scene_schema_version=1,scene_id=13,scene_version=1,scene_name="Table",
                        objects=[object_(5, "cup", "object"), object_(7, "box", "object")])
    return bind_confirmed_hands(turn.task_intent, world,
        arm_states=states,held=actual,by_arm={},assets=None,aliases={},held_roles=turn.held_roles)


@pytest.mark.parametrize("text", ["把夹爪中的杯子放到盒子里", "Put the cup you're holding in the box."])
def test_named_source_and_actual_hand_must_both_match(text):
    t = understand(text, response())
    t = BrainTurn.model_validate_json(t.model_dump_json())
    assert t.held_roles == ["s"] and t.task_intent.entities[0].semantic_name == "cup"
    assert bind(t, 5).entities[0].scene_object_ids == [5]
    for held in (None, 7):
        with pytest.raises(ValueError, match="grounding_missing: held_item"):
            bind(t, held)
    arms=Obj(arms={"left":Obj(state_known=True,holding_object=7),
                   "right":Obj(state_known=True,holding_object=5)})
    assert bind(t, None, arms).entities[0].scene_object_ids == [5]
    assert not t.task_intent.entities[0].scene_object_ids


def test_ordinary_role_never_becomes_a_held_source():
    text = "Put the cup into the box."
    with pytest.raises(ValidationError):
        understand(text, response())
    t = understand(text, response(ref=False))
    assert not t.held_roles
    assert bind(t, 7) is t.task_intent


def test_held_placeholder_cannot_erase_a_quoted_product():
    text = "Place the banana in your hand in the box."
    raw = response("held_item")
    raw["e"][0]["al"] = ["banana in your hand"]
    with pytest.raises(ValueError, match="grounding_binding_conflict"):
        bind_language_roles(understand(text, raw), {}, text, known(), {})


def test_cannot_forge_held_role_outside_the_response_grammar():
    raw = response()
    raw["e"][0]["n"]["object_id"] = 5
    with pytest.raises(ValidationError):
        understand("Put the cup in your hand in the box.", raw)


@pytest.mark.parametrize("operation", ["move_relative", "update"])
@pytest.mark.parametrize("size", [1,2])
def test_distinct_roles_cannot_move_an_object_relative_to_itself(operation,size):
    from robot_agent_brain.scene.editor import SceneEditor
    edit = Obj(operation=operation, relation="right_of")
    anchor = object_(7, "item")
    targets = [object_(7, "item"), object_(9, "item")][:size]
    before = deepcopy(targets)
    with pytest.raises(ValueError, match="grounding_binding_invalid: self_placement object=7"):
        SceneEditor._modify(None, edit, targets, anchor, None)
    assert targets == before


def test_unstated_subject_can_only_see_the_previous_confirmed_step():
    from robot_agent_brain.models.fusion_domains import scene_payload
    from robot_agent_brain.models.request_schema import validate_reference_authority
    from robot_agent_brain.models.qwen_http import QwenProviderError
    scope = {
        "recent": {"ids":[17],"names":["cup"],"current":True,"step_result":True,"turn_id":"receipt"},
        "older": {"ids":[4],"names":["cup"]},
    }
    cmd = "Finally move forward five centimeters."
    view = scene_payload({"focus":scope}, cmd)
    assert list(view["focus"]) == ["recent"] and "turn_id" not in view["focus"]["recent"]
    def bind_handle(key):
        task = {"scene_edit":{"entities":[{"entity_id":"s", "focus_handle":key}],
                              "operations":[{"operation":"translate","target":"s"}]}}
        return validate_reference_authority(task, cmd, focus=scope, whole_edits=True)
    assert bind_handle("recent")["scene_edit"]["entities"][0]["scene_object_ids"] == [17]
    with pytest.raises(QwenProviderError):
        bind_handle("older")
    del scope["recent"]["step_result"]
    assert "focus" not in scene_payload({"focus":scope}, cmd)
    with pytest.raises(QwenProviderError):
        bind_handle("recent")
