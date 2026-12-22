"""Grounding takes roles, never a second reading of the instruction."""

import pytest

from robot_agent_brain.contracts.scene import SceneConfig
from robot_agent_brain.contracts.spatial import SpatialRelation
from robot_agent_brain.grounding.scene_grounder import GroundingAmbiguous, SceneGrounder
from robot_agent_brain.planning.task_expander import TaskExpander
from robot_agent_brain.scene.bootstrapper import make_object
from test_recent_session_regressions import robot_task


@pytest.fixture()
def world():
    return SceneConfig(scene_schema_version=1, scene_id=1, scene_version=1, scene_name="groups",
                       objects=[make_object(oid, "cube", "cube", (x, 0, .1), category="object")
                                for oid, x in [(7, 0), (1, -.45), (3, .25), (5, .42)]])


def transfers(task, world, overrides=None):
    pipeline = SceneGrounder(aliases={"魔方": "cube"}, legacy_transfers=False)
    bound = pipeline.ground(task, world, overrides)
    expanded = TaskExpander().expand(bound, world)
    ids = {role.entity_id: role.scene_object_id for role in expanded.entities}
    return [(ids[row.source], ids[row.destination]) for row in expanded.operations]


@pytest.mark.parametrize("words", ["把其他魔方放到最左边的魔方上", "把其余的魔方堆到最左边那个上面。",
                                   "Stack all the other cubes on the leftmost cube.", "typed"])
def test_all_is_a_set_difference_after_role_selection(words, world):
    task = robot_task(words, quantity_mode="all", all_available=True, exclude_scene_object_ids=[3])
    task.entities[1].scene_object_ids = []
    task.spatial_relations = [SpatialRelation(subject="dest", relation="leftmost")]
    before = task.model_dump()
    assert transfers(task, world) == [(7, 1), (5, 1)]
    assert task.model_dump() == before


def test_role_separation_preserves_source_selection_and_ties(world):
    task = robot_task("把其他魔方放到最左边的魔方上", quantity_mode="all", all_available=True)
    task.spatial_relations = [SpatialRelation(subject="source", relation="farthest", reference="dest")]
    assert transfers(task, world) == [(5, 1)]
    task.entities[1].scene_object_ids = []
    with pytest.raises(GroundingAmbiguous) as info:
        transfers(task, world)
    assert info.value.entity.entity_id == "dest"
    assert {item.object_id_in_scene for item in info.value.candidates} == {1, 3, 5, 7}
    task.entities[1].scene_object_ids = [99]
    with pytest.raises(ValueError, match="grounding_binding_invalid: dest"):
        transfers(task, world)
    task.entities[1].scene_object_ids = []
    task.entities[1].semantic_name = "absent"
    with pytest.raises(ValueError, match="grounding_missing: dest"):
        transfers(task, world)


def test_no_widening_of_a_missing_group_or_shrinking_an_explicit_one(world):
    words = "把其他魔方放到最左边的魔方上"
    task = robot_task(words, quantity_mode="all", all_available=True, exclude_scene_object_ids=[3, 5, 7])
    with pytest.raises(ValueError, match="grounding_missing"):
        transfers(task, world)
    task = robot_task(words, quantity_mode="all", count=2, scene_object_ids=[1, 7])
    with pytest.raises(ValueError, match="grounding_binding_conflict"):
        transfers(task, world)


def test_membership_check_does_not_reorder_a_permutation(world):
    task = robot_task("Move the rightmost two cubes.", quantity_mode="all", count=2)
    task.spatial_relations = [SpatialRelation(subject="source", relation="rightmost")]
    assert transfers(task, world) == [(5, 1), (3, 1)]
    assert transfers(task, world, {"source": [3, 5]}) == [(3, 1), (5, 1)]


@pytest.mark.parametrize("words", ["拿起其余的方块", "Pick up the remaining cubes."])
def test_reference_scope_resolves_from_wire_without_reinterpreting_count_or_role(words, world):
    from robot_agent_brain.models.fusion_domains import decode_output
    from robot_agent_brain.models.fusion_roles import parse_turn
    from robot_agent_brain.session.dialogue_state import DialogueState
    from test_fusion_roles import grasp, grammar

    stage = grammar(words)
    raw = grasp()
    raw["e"][0].update(n="cube", c="object", al=["方块" if not words.isascii() else "cubes"],
                       base="except_focus", ct=2)
    turn = parse_turn(decode_output("robot_task", stage.schema, raw, True), words)
    assert turn.focus_complements == ["s"]
    memory = DialogueState(last_entity_ids=[7, 5])
    assert memory.contextualize(words, world, typed_scope=True) == words
    updated = memory.bind_complements(turn, world)
    source, = updated.task_intent.entities
    assert source.exclude_scene_object_ids == [5, 7]
    assert source.count == 2 and not source.all_available
    assert not turn.task_intent.entities[0].exclude_scene_object_ids
    assert SceneGrounder(legacy_transfers=False).ground(updated.task_intent, world).entities[0].scene_object_ids == [1, 3]
    with pytest.raises(ValueError, match="dialogue_reference_missing"):
        DialogueState(last_entity_ids=[99]).bind_complements(turn, world)
    with pytest.raises(ValueError, match="dialogue_reference_missing"):
        DialogueState(last_entity_ids=[7], incomplete_focus_set=True).bind_complements(turn, world)


def test_scene_omission_never_subtracts_conversation_focus_and_old_roles_remain_readable():
    from robot_agent_brain.models.fusion_domains import decode_output
    from robot_agent_brain.models.fusion_roles import expand_roles, parse_turn
    from test_fusion_roles import grammar, grasp

    words = "Move the remaining three tools except the middle one."
    raw = grasp()
    raw["e"][0].update(base="scene", by=[{"om":{"rl":"middle", "pool":3}}])
    schema = grammar(words).schema
    turn = parse_turn(decode_output("robot_task", schema, raw, True), words)
    assert not turn.focus_complements and turn.role_exclusions["s"][0].pool == 3
    assert not turn.task_intent.entities[0].exclude_scene_object_ids
    raw["v"] = "u.roles.v5"
    del raw["e"][0]["base"]
    expanded = expand_roles(raw, {}, [], [])
    assert expanded["e"][0]["aa"]


@pytest.mark.parametrize("word, expected", [("boxes", "box"), ("cups", "cup"),
                                              ("GLASS", "glass"), ("scope", "scope"),
                                              ("axes", "axes"), ("dogs", "dogs")])
def test_only_unique_catalogue_inflections_are_aliases(word, expected):
    from robot_agent_brain.asset_name_normalization import matched_term
    assert matched_term(word, {"glass", "box", "cup", "cupboard", "hot dog", "axe", "ax"}) == expected


def test_recovery_requires_attested_words_at_model_boundary():
    from robot_agent_brain.models.failure_context import (failure_context_wire_schema, expand_revision,
                                                        FailureContextRequest)
    from jsonschema import Draft202012Validator
    request = FailureContextRequest(root_failure_turn_id="web-8", current_user_text="Left of the table")
    wire = Draft202012Validator(failure_context_wire_schema(fusion=True, current_text=request.current_user_text))
    change = {"subject_role":"source", "field":"selection", "value":{"reference":"table", "relation":"left"}}
    reply = {"decision":"continue_task", "amendments":[change], "resolved_instruction":"Pick the left cup"}
    assert not wire.is_valid(reply)
    change["evidence"] = {"source":"current_user_text", "text":"on the right"}
    with pytest.raises(ValueError, match="evidence_not_in_answer"):
        expand_revision(reply, request)
    change["evidence"]["text"] = request.current_user_text
    assert wire.is_valid(reply)
    assert expand_revision(reply, request).amendments[0].evidence == change["evidence"]
