"""Ranked subsets have one definition for planning, editing and questions."""
import pytest

from robot_agent_brain.contracts.spatial import SpatialRelation, ResolvedSelectionRelation
from robot_agent_brain.contracts.task_intent import TaskIntent
from robot_agent_brain.grounding.scene_grounder import GroundingAmbiguous, SceneGrounder
from robot_agent_brain.grounding.scene_object_selector import SceneObjectSelector
from robot_agent_brain.grounding.semantic_entity_selector import SemanticEntitySelector
from test_recolored_selection import Library, item, entity_, scene_


def bind(scene, where, *, edit=False, **quantity):
    entity = entity_(**quantity)
    conditions = [SpatialRelation(subject="apple", relation=where)]
    if edit:
        members = SceneObjectSelector(assets=Library()).resolve("apple", [entity], conditions,
                                                               scene, allow_partial=True)
        return [obj.object_id_in_scene for obj in members]
    result = SceneGrounder(assets=Library()).ground(TaskIntent(
        instruction="opaque", entities=[entity], operations=[], spatial_relations=conditions), scene)
    return result.entities[0].scene_object_ids


@pytest.mark.parametrize("edit", [True, False])
def test_ranking_uses_the_requested_number_and_keeps_ties_at_the_cutoff(edit):
    three = scene_(item(72, -.1), item(60, 0.), item(20, .1))
    exact = dict(count=2, quantity_mode="all", select_count_from_candidates=edit)
    assert bind(three, "rightmost", edit=edit, **exact) == [20,60]
    two = scene_(item(5,.3),item(3,.2))
    assert bind(two, "rightmost", edit=edit, **exact) == [5,3]
    tied = scene_(item(31,.0),item(8,.0),item(43,.1))
    with pytest.raises(GroundingAmbiguous):
        bind(tied, "rightmost", edit=edit, **exact)
    assert set(bind(tied, "leftmost", edit=edit, **exact)) == {8,31}
    assert bind(three, "leftmost", edit=edit, count=3, quantity_mode="candidate_pool") == [72]
    assert bind(three, "rightmost", edit=edit, count=3, quantity_mode="all", all_available=True) == [20]


def test_nearest_supports_a_requested_number():
    scene = scene_(item(32,.4),item(9,-.05),item(33,.2))
    role = entity_(count=2, quantity_mode="all")
    result = SemanticEntitySelector(assets=Library()).select(
        role.entity_id, [role], [], scene,
        resolved_relations={role.entity_id: [ResolvedSelectionRelation(
            relation="nearest",reference_object_id=0)]})
    assert [row.object_id_in_scene for row in result] == [9,33]
