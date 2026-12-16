"""Robot transfers bind the original category source to current Scene instances."""
import pytest

from robot_agent_brain.contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset
from robot_agent_brain.contracts.task_intent import TaskIntent
from robot_agent_brain.grounding.scene_grounder import GroundingAmbiguous, SceneGrounder
from robot_agent_brain.planning.task_expander import TaskExpander
from robot_agent_brain.semantics.transfer_selection import bind_transfer_category
from test_recolored_selection import item, scene_


def fixture():
    data = [('apple', '苹果', 'fruit'), ('banana', '香蕉', 'fruit'), ('tray', '托盘', 'container'),
            ('marker', '记号笔', 'tool'), ('pen', '钢笔', 'tool')]
    catalog = AssetCatalogSnapshot.from_items([
        CatalogAsset(asset_key=f'model:{i}', name=n, category=category, aliases=(zh,),
                     metadata_ref=n)
        for i, (n, zh, category) in enumerate(data, 1)], [])
    scene = scene_(*(item(i, 0.1*i, n, n, category, '#FF0000' if i == 7 else None)
                     for i, (n, _, category) in zip((7, 8, 13, 10, 11), data)))
    return scene, catalog


def intent(text, sources):
    return TaskIntent(instruction=text, entities=[
        *[dict(entity_id=n, semantic_name=n, category='fruit', tags=['水果']) for n in sources],
        dict(entity_id='tray', semantic_name='tray', category='container')],
        operations=[dict(operation_id=f'op-{i}', task_type='pick_and_place',
                         source=n, destination='tray',
                         placement_target={'kind':'container_interior','reference':'tray','relation':'inside'}) for i, n in enumerate(sources, 1)])


def bound(text, sources):
    scene, catalog = fixture()
    normalized = bind_transfer_category(intent(text, sources), scene, catalog, {})
    task = TaskExpander().expand(SceneGrounder().ground(normalized, scene), scene)
    ids = {e.entity_id: e.scene_object_id for e in task.entities}
    return [(ids[o.source], ids[o.destination]) for o in task.operations]


@pytest.mark.parametrize('sources', [['apple'], ['fruit'], ['apple', 'banana']])
def test_completes_all_members_even_if_u_names_only_examples(sources):
    assert bound('把水果放进托盘里', sources) == [(7, 13), (8, 13)]


@pytest.mark.parametrize('text,expected', [
    ('把红色水果放进托盘里', [7]), ('把两个水果放进托盘里', [7, 8]),
    ('把工具放进托盘里', [10, 11]), ('把除了香蕉以外的水果放进托盘里', [7]),
    ('除了香蕉，把水果放到托盘', [7]), ('put all the fruit except bananas into the tray', [7]),
    ('place two fruits on the tray', [7, 8])])
def test_category_modifiers_and_catalog_vocabulary(text, expected):
    assert bound(text, ['apple']) == [(oid, 13) for oid in expected]


def test_count_and_color_cannot_be_relaxed_to_every_member():
    with pytest.raises(GroundingAmbiguous):
        bound('把一个水果放进托盘里', ['apple'])
    with pytest.raises(ValueError, match='grounding_missing'):
        bound('把三个水果放进托盘里', ['apple'])
    with pytest.raises(ValueError, match='grounding_missing'):
        bound('把蓝色水果放进托盘里', ['fruit'])


@pytest.mark.parametrize('text', ['只把苹果放进托盘里', '把水果篮放到桌上',
                                   '把苹果放在水果右边', '把它放到水果旁边'])
def test_unrelated_category_words_do_not_widen_the_source(text):
    scene, catalog = fixture()
    original = intent(text, ['apple'])
    assert bind_transfer_category(original, scene, catalog, {}) is original


def test_concrete_apple_source_cannot_expand_to_a_banana():
    assert bound('只把苹果放进托盘里', ['apple', 'banana']) == [(7, 13)]


def test_validator_rejects_commands_missing_an_expanded_category_member():
    from robot_agent_brain.errors import BrainError
    from test_atomic_plan_validator import check, transfer
    scene, catalog = fixture()
    normalized = bind_transfer_category(intent('把水果放进托盘里', ['apple']), scene, catalog, {})
    task = TaskExpander().expand(SceneGrounder().ground(normalized, scene), scene)
    check(transfer(7, 13) + transfer(8, 13), task, scene=scene)
    with pytest.raises(BrainError, match="atomic_plan_operation_coverage_mismatch"):
        check(transfer(7, 13), task, scene=scene)
