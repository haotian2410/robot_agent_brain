from types import SimpleNamespace as NS

import pytest

from robot_agent_brain.application import BrainApplication
from robot_agent_brain.contracts.spatial import SpatialRelation
from robot_agent_brain.models.failure_context import failure_context_wire_schema


def verify(value, relation, *, anchor="table", subject="tool", scope="selection",
           quote="桌面左侧的", route="robot_task", role="source", extra_entities=()):
    entities = [NS(entity_id="tool", semantic_name="screwdriver"),
                NS(entity_id="veg", semantic_name="broccoli"), *extra_entities]
    rel = SpatialRelation(subject=subject, relation=relation, scope=scope, reference=anchor)
    payloads = {
        "robot_task": {"task_intent": NS(entities=entities, spatial_relations=[rel],
                                         operations=[NS(source="tool", destination="veg")])},
        "scene_edit": {"scene_edit": NS(entities=entities, relations=[rel], operations=[NS(target="tool")])},
        "scene_query": {"scene_query": NS(entities=entities, relations=[rel], target="tool", reference="veg")},
        "scene_layout": {"arrangement_spec": NS(members=entities[:1], selection_relations=[rel])},
    }
    evidence = {"accepted_amendments": [dict(subject_role=role, field="selection", value=value,
                                              evidence={"source": "current_user_text", "text": quote})]}
    BrainApplication._validate_recovery_u_conditions(NS(**payloads[route]), evidence,
                                                     aliases={"西兰花": "broccoli"})


@pytest.mark.parametrize("route", ["robot_task", "scene_edit", "scene_query", "scene_layout"])
def test_historical_side_and_structured_predicate(route):
    verify("left_side", "left", route=route)
    verify({"relation": "left", "reference": "桌面"}, "left_of", route=route)


@pytest.mark.parametrize("side,relative", [("left", "left_of"), ("right", "right_of"),
                                         ("front", "front_of"), ("back", "behind"),
                                         ("up", "above"), ("down", "below")])
def test_directional_selection_preserves_named_anchor(side, relative):
    verify({"relation": relative, "reference": "西兰花"}, side, anchor="veg", quote="")
    with pytest.raises(ValueError, match="condition_lost:selection"):
        verify({"relation": relative, "reference": "西兰花"}, side, anchor="table", quote="")


@pytest.mark.parametrize("changes", [dict(relation="right"), dict(relation="leftmost", anchor=None),
                                     dict(relation="left", anchor="veg"), dict(relation="left", anchor=None),
                                     dict(relation="left", subject="veg"), dict(relation="left", scope="goal")])
def test_incomplete_or_misapplied_selection_still_stops(changes):
    with pytest.raises(ValueError, match="condition_lost:selection"):
        verify("left_side", **changes)


def test_nearest_and_distinct_reference_ids():
    verify({"relation": "nearest", "reference": "veg"}, "nearest", anchor="veg")
    second = NS(entity_id="veg2", semantic_name="broccoli")
    for reference in ("veg2", "西兰花"):
        with pytest.raises(ValueError, match="condition_lost:selection"):
            verify({"relation": "nearest", "reference": reference}, "nearest", anchor="veg",
                   extra_entities=[second])


def test_extremum_and_half_are_distinct_in_both_directions():
    verify({"relation": "leftmost", "reference": None}, "leftmost", anchor=None)
    with pytest.raises(ValueError, match="condition_lost:selection"):
        verify({"relation": "leftmost", "reference": None}, "left", anchor="table")


def test_selection_cannot_be_proved_by_entity_id_named_after_predicate():
    with pytest.raises(ValueError, match="condition_lost:selection"):
        verify("leftmost", "rightmost", anchor=None, subject="leftmost", role="leftmost",
               extra_entities=[NS(entity_id="leftmost", semantic_name="screwdriver")])


def test_wire_schema_exposes_u_predicates_and_requires_reference_key():
    schema = failure_context_wire_schema()["$defs"]
    assert set(schema["RecoverySpatialSelection"]["required"]) == {"relation", "reference"}
    assert {"left", "leftmost", "nearest"} <= set(schema["SpatialRelationType"]["enum"])


def test_legacy_distance_selector_recovers_named_reference_only_from_evidence():
    verify("nearest", "nearest", anchor="veg", quote="离西兰花最近的")
    with pytest.raises(ValueError, match="condition_lost:selection"):
        verify("nearest", "nearest", anchor="table", quote="离西兰花最近的")


def test_two_objects_in_one_table_half_still_need_clarification():
    from robot_agent_brain.contracts.task_intent import TaskIntent
    from robot_agent_brain.grounding.scene_grounder import GroundingAmbiguous, SceneGrounder
    from test_recolored_selection import item, scene_

    scene = scene_(item(10, -0.25), item(11, -0.10))
    intent = TaskIntent(instruction="桌面左侧的苹果", entities=[
        {"entity_id": "apple", "semantic_name": "apple", "category": "fruit"},
        {"entity_id": "table", "semantic_name": "table", "category": "surface"}],
        operations=[], spatial_relations=[{"subject": "apple", "relation": "left", "reference": "table"}])
    with pytest.raises(GroundingAmbiguous):
        SceneGrounder().ground(intent, scene)
    extreme = intent.model_copy(update={"spatial_relations": [
        SpatialRelation(subject="apple", relation="leftmost")]})
    assert SceneGrounder().ground(extreme, scene).entities[0].scene_object_ids == [10]
