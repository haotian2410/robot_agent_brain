import math

import pytest

from robot_agent_brain.config import BrainConfig, LayoutDefaults
from robot_agent_brain.contracts.asset_library import BrainAssetView
from robot_agent_brain.contracts.turn import SceneEditPlan
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.editor import SceneEditor
from robot_agent_brain.scene.geometry import world_bounds
from robot_agent_brain.scene.scene_graph import world_transform
from robot_agent_brain.scene.scene_manager import SceneManager
from test_query_scene_continuity import supported_scene


def bounds(editor, scene, oid):
    obj = SceneIndex(scene).object(oid)
    return world_bounds(editor._facts().asset(obj, scene), world_transform(scene, oid))


@pytest.mark.parametrize("spread,relation,region", [(.19, "on", "right_half"), (.76, "on", "right_half"),
                                                    (.19, "right_of", None), (.76, "on", "right_front")])
def test_move_collection_to_table_region_preserves_members(spread, relation, region):
    from test_query_scene_continuity import set_transform
    scene = supported_scene()
    scene.objects[2] = scene.objects[1].model_copy(deep=True, update={"object_id_in_scene": 2})
    for i, sign in ((1, -1), (2, 1)):
        set_transform(scene, i, position=(sign * spread / 2, 0., .045))
    original = scene.raw_document()
    editor = SceneEditor(BrainConfig().load_assets(), prefer_edge_clearance=True)
    plan = SceneEditPlan(entities=[dict(entity_id="a", semantic_name="apple", category="fruit",
                                        count=2, quantity_mode="all")],
        operations=[dict(operation="move_relative", target="a", relation=relation, reference="table",
                         placement_region=region)])
    result = editor.edit_result(plan, scene, defaults=LayoutDefaults())
    after = SceneManager(scene).apply_patch(result.patch)
    assert scene.raw_document() == original
    assert after.scene_version == scene.scene_version + 1
    for i in (1, 2):
        low, _ = bounds(editor, after, i)
        assert low[0] >= -1e-8
        if region == "right_front":
            assert low[1] >= -1e-8
        assert low[2] == pytest.approx(bounds(editor, after, 0)[1][2])
        assert SceneIndex(after).semantic(i).support == 0
        assert not editor._overlaps(SceneIndex(after).object(i), after)
    if spread < .2:
        assert world_transform(after, 2).position[0] - world_transform(after, 1).position[0] == pytest.approx(spread)


def relative_plan(**kwargs):
    return SceneEditPlan(entities=[
        dict(entity_id="n", semantic_name="banana", category="fruit"),
        dict(entity_id="a", semantic_name="apple", category="fruit"),
    ], operations=[dict(operation="add", target="n", reference="a", relation="left_of", **kwargs)])


def test_fusion_prefers_room_for_further_edits_only_on_automatic_spawn():
    scene = supported_scene()
    scene = scene.model_copy(update={"objects": scene.objects[:1]})
    assets = BrainConfig().load_assets()
    minimum, maximum = (-.35, -.24), (.35, .24)
    settings = LayoutDefaults(scene_edit_workspace_min=minimum, scene_edit_workspace_max=maximum)
    def allocate(seed, enabled, **kwargs):
        editor = SceneEditor(assets, seed=seed, prefer_edge_clearance=enabled)
        intent = SceneEditPlan(entities=[dict(entity_id="x", semantic_name="banana", category="fruit")],
                               operations=[dict(operation="add", target="x", **kwargs)])
        result = editor.edit_result(intent, scene, defaults=settings)
        after = SceneManager(scene).apply_patch(result.patch)
        lo, hi = bounds(editor, after, result.created_object_ids[0])
        return min(min(lo[i] - minimum[i], maximum[i] - hi[i]) for i in (0, 1))
    improvements = [allocate(s, True) - allocate(s, False) for s in range(8)]
    assert min(improvements) >= -1e-6 and max(improvements) > 0
    explicit = dict(reference="table", relation="on", placement_hint="center")
    assert allocate(0, True, **explicit) == allocate(0, False, **explicit)


def test_relative_move_reserves_room_without_changing_the_support():
    scene = supported_scene()
    editor = SceneEditor(BrainConfig().load_assets(), prefer_edge_clearance=True)
    plan = relative_plan()
    plan.operations[0] = plan.operations[0].model_copy(update={"operation":"move_relative", "relation":"right_of"})
    outcome = editor.edit_result(plan, scene, defaults=LayoutDefaults())
    after = SceneManager(scene).apply_patch(outcome.patch)
    assert bounds(editor, after, 2)[0][0] - bounds(editor, after, 1)[1][0] == pytest.approx(.05)
    assert bounds(editor, after, 2)[0][2] == pytest.approx(bounds(editor, after, 0)[1][2])
    assert bounds(editor, after, 1) == bounds(editor, scene, 1)


def left_of_apple(room, **kwargs):
    scene = supported_scene()
    editor = SceneEditor(BrainConfig().load_assets())
    banana = editor.assets.find_by_name("banana")[0]
    apple_left = bounds(editor, scene, 1)[0][0]
    # Default 90-degree yaw puts the banana's local Y span on world X.
    min_x = apple_left - banana.dimensions_m[1] - room
    defaults = LayoutDefaults(scene_edit_workspace_min=(min_x, -.3), scene_edit_workspace_max=(.4, .3))
    before = scene.raw_document()
    try:
        result = editor.edit_result(relative_plan(**kwargs), scene, defaults=defaults)
    finally:
        assert scene.raw_document() == before
    final = SceneManager(scene).apply_patch(result.patch)
    box = bounds(editor, final, result.created_object_ids[0])
    assert box[0][2] == pytest.approx(bounds(editor, scene, 0)[1][2])
    return apple_left - box[1][0], result.assumptions


@pytest.mark.parametrize("room,expected", [(.1, .05), (.034, .03), (.025, .02), (.015, .01), (0., 0.)])
def test_highest_fitting_tier(room, expected):
    gap, assumptions = left_of_apple(room)
    assert gap == pytest.approx(expected)
    assert f"add_clearance_m={expected:g}" in assumptions


def test_even_contact_would_exceed_workspace():
    with pytest.raises(ValueError, match="scene_edit_(workspace_exceeded|layout_collision)"):
        left_of_apple(-.01)


def test_blocked_side_uses_closest_permitted_lateral_boundary():
    from test_component_runtime import object_
    scene = supported_scene()
    neighbour = object_(2, "apple", position=(-.06,.012,.045),
                        metadata_ref="$DEMO_LIBRARY/2", support=0)
    scene = scene.model_copy(update={"objects":[*scene.objects[:2],neighbour]})
    edit = SceneEditPlan(entities=[
        dict(entity_id="n",semantic_name="banana",category="fruit"),
        dict(entity_id="r",semantic_name="apple",category="fruit",scene_object_ids=[1])],
        operations=[dict(operation="add",target="n",reference="r",relation="right_of")])
    editor = SceneEditor(BrainConfig().load_assets(),prefer_edge_clearance=True)
    result = editor.edit_result(edit,scene)
    after = SceneManager(scene).apply_patch(result.patch)
    new, = result.created_object_ids
    lo,hi = bounds(editor,after,new)
    assert lo[0] - bounds(editor,scene,1)[1][0] == pytest.approx(.05)
    assert bounds(editor,scene,2)[0][1] - hi[1] == pytest.approx(.05)
    assert bounds(editor,scene,1) == bounds(editor,after,1)
    assert bounds(editor,scene,2) == bounds(editor,after,2)


def test_explicit_touch_and_measured_offset():
    assert left_of_apple(.1, placement_hint="touching")[0] == pytest.approx(0.)
    clause = "在苹果左边间隔2厘米新增香蕉"
    offset = dict(basis="edge_to_edge", measurement=dict(operation_id="op-1", field="placement_offset",
                  clause=clause, phrase="2厘米", value=2, unit="cm"))
    assert left_of_apple(.1, placement_offset=offset)[0] == pytest.approx(.02)
    with pytest.raises(ValueError):
        left_of_apple(.01, placement_offset=offset)


def test_private_group_repositions_first_add_for_second_center():
    scene = supported_scene()
    scene = scene.model_copy(update={"objects": scene.objects[:1]})
    editor = SceneEditor(BrainConfig().load_assets())
    plan = SceneEditPlan(entities=[dict(entity_id=n, semantic_name=n, category="fruit") for n in ("apple", "banana")],
        operations=[dict(operation="add", target="apple", reference="table", relation="on"),
                    dict(operation="add", target="banana", reference="table", relation="on", placement_hint="center")])
    result = editor.edit_result(plan, scene, defaults=LayoutDefaults())
    final = SceneManager(scene).apply_patch(result.patch)
    first, second = [bounds(editor, final, i) for i in result.created_object_ids]
    assert [(second[1][i] + second[0][i]) / 2 for i in (0, 1)] == pytest.approx([0, 0])
    assert max(max(a-d, c-b) for a,b,c,d in zip(first[0][:2],first[1],second[0],second[1])) >= .05 - 1e-9
    assert "add_clearance_m=0.05" in result.assumptions
    assert final.scene_version == scene.scene_version + 1 and len(scene.objects) == 1


@pytest.mark.parametrize("raw", [None, [0, 0, 0, 0], [1, 2], "invalid", [False, 0, 0, 1], [math.nan, 0, 0, 1]])
def test_invalid_optional_ols_orientation_matches_panel_fallback(raw):
    data = BrainConfig().load_assets().find_by_name("banana")[0].model_dump()
    view = BrainAssetView.model_validate(dict(data, placement_quaternion_xyzw=raw))
    assert view.edit_placement_quaternion == pytest.approx((0, 0, math.sqrt(.5), math.sqrt(.5)))


def test_asset_specific_pitch_controls_support_height_and_patch():
    scene = supported_scene()
    assets = BrainConfig().load_assets()
    model = assets.find_by_name("banana")[0]
    q = (0., math.sqrt(.5), 0., math.sqrt(.5))
    assets._views[model.metadata_ref] = model.model_copy(update={"placement_quaternion_xyzw": q})
    editor = SceneEditor(assets)
    result = editor.edit_result(relative_plan(), scene)
    final = SceneManager(scene).apply_patch(result.patch)
    oid, = result.created_object_ids
    low, high = bounds(editor, final, oid)
    assert SceneIndex(final).transform(oid).quaternion_xyzw == pytest.approx(q)
    assert low[2] == pytest.approx(bounds(editor, scene, 0)[1][2])
    assert high[2] - low[2] == pytest.approx(model.dimensions_m[0])


def test_container_floor_under_pitched_new_asset():
    from robot_agent_brain.scene.layout_geometry import ContainerInteriorGeometry
    from test_scene_layout_relations import _scene_with_box

    assets = BrainConfig().load_assets()
    banana = assets.find_by_name("banana")[0]
    assets._views[banana.metadata_ref] = banana.model_copy(update={"placement_quaternion_xyzw":
        (math.sqrt(.5), 0., 0., math.sqrt(.5))})
    interior = ContainerInteriorGeometry((-.15, -.15, -.07), (.15, .15, .17), -.07, verified=True)
    editor = SceneEditor(assets, layout_interiors={"model:5": interior})
    scene = _scene_with_box()
    plan = SceneEditPlan(entities=[dict(entity_id="n", semantic_name="banana", category="fruit"),
                                   dict(entity_id="b", semantic_name="box", category="container")],
                         operations=[dict(operation="add", target="n", relation="inside", reference="b")])
    result = editor.edit_result(plan, scene)
    final = SceneManager(scene).apply_patch(result.patch)
    oid, = result.created_object_ids
    assert bounds(editor, final, oid)[0][2] == pytest.approx(world_transform(scene, 3).position[2] + interior.floor_z_m)
