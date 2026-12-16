import pytest

from robot_agent_brain.contracts.task_intent import TaskEntity, TaskIntent
from robot_agent_brain.grounding.scene_grounder import GroundingAmbiguous, SceneGrounder
from test_recolored_selection import Library, item, scene_


class Catalog(Library):
    models = {"marker": ("marker", ("笔", "文具")),
              "screwdriver": ("screwdriver", ("螺丝刀",))}

    def resolve(self, ref, kind=None):
        return super().resolve(ref, kind).model_copy(update={"category": "tool"})


def bind(objects, *, tags=("笔",), name="pen", excluded=()):
    entity = TaskEntity(entity_id="subject", semantic_name=name, tags=list(tags),
                        category="tool", exclude_scene_object_ids=list(excluded))
    intent = TaskIntent(instruction="把笔放到篮子里", entities=[entity], operations=[])
    task = SceneGrounder(assets=Catalog(), aliases={"笔": "pen"}).ground(intent, scene_(*objects))
    return task.entities[0].scene_object_ids


def marker(oid, category="graspable"):
    return item(oid, 0, "Marker", "marker", category)


def test_imported_category_uses_catalog_noun_tag():
    objects = [marker(9), item(10, 0, "Screwdriver", "screwdriver", "graspable")]
    assert bind(objects) == [9]
    assert bind(objects, name="") == [9]
    with pytest.raises(ValueError, match="grounding_missing"):
        bind(objects, name="stapler", tags=("文具",))
    with pytest.raises(ValueError, match="grounding_missing"):
        bind([marker(9, "container")])


def test_tag_selection_preserves_ambiguity_and_exclusions():
    with pytest.raises(GroundingAmbiguous):
        bind([marker(9), marker(11)])
    assert bind([marker(9), marker(11)], excluded=(9,)) == [11]
