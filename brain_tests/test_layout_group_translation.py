"""A freely located row is a rigid set, independent of language or material."""
from random import Random

import pytest

from robot_agent_brain.contracts.arrangement import ArrangementSpec
from robot_agent_brain.planning.layout_planner import plan_arrangement
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.scene.group_translation import nearest_translation
from robot_agent_brain.scene.scene_manager import SceneManager
from test_layout_transaction import setup


def translate(bounds, obstacles, *, width=20, margin=0, clearance=0):
    return nearest_translation(bounds, [(i,*o) for i,o in enumerate(obstacles)],
                               [-width,-width], [width,width], margin=margin, clearance=clearance)


BOX = ((-1,-1,0),(1,1,3))


def test_shift_preserves_exact_clearance_and_checks_both_axes():
    wall = ((-2,-10,0),(1,10,1))
    bar = ((-10,-1,1),(10,2,2))
    above = ((-20,-20,3),(20,20,4))
    assert translate([BOX], [above]) == (0,0)
    assert translate([BOX], [wall,bar,above], clearance=1) == (3,-3)
    assert translate([BOX], [wall,bar], width=4, margin=1, clearance=1) is None
    assert translate([BOX], [wall,bar], width=4, clearance=1) == (3,-3)
    assert translate([BOX], [], width=1, margin=.001) is None


def test_integer_rectangles_match_independent_brute_force_on_grid():
    # With integer boxes, margins and clearance a closest solution has integer
    # coordinates, including zero-width gaps between two exclusion rectangles.
    rand = Random(429)
    for _ in range(200):
        def rect():
            x,y = rand.randint(-6,4),rand.randint(-6,4)
            return ((x,y,0),(x+rand.randint(1,4),y+rand.randint(1,5),1))
        bounds = [rect() for _ in range(rand.randint(1,3))]
        obstacles = [rect() for _ in range(rand.randint(1,6))]
        gap = rand.randint(0,1)
        def legal(x,y):
            for lo,hi in bounds:
                for i,d in enumerate((x,y)):
                    if lo[i]+d < -5 or hi[i]+d > 5:
                        return False
                for a,b in obstacles:
                    if all(lo[i]+d < b[i]+gap and hi[i]+d > a[i]-gap for i,d in enumerate((x,y))):
                        return False
            return True
        possible = [x*x+y*y for x in range(-13,14) for y in range(-13,14) if legal(x,y)]
        best = translate(bounds, obstacles, width=6, margin=1, clearance=gap)
        if possible:
            assert best and legal(*best) and sum(c*c for c in best) == min(possible)
        else:
            assert best is None


def center_obstacle():
    scene, initial, editor = setup()
    data = initial.model_dump()
    data.update(arrangement_id="arr-obstacle", pattern={"kind":"line","axis":"x"})
    data["items"]["requested_count"] = 1
    block = ArrangementSpec.model_validate(data)
    manager = SceneManager(scene)
    manager.apply_patch(editor.layout_result(block, plan_arrangement(block), scene).patch)
    data["arrangement_id"] = "arr-row"
    data["items"]["requested_count"] = 3
    data["spacing"] = {"mode":"auto", "auto":True}
    return manager, data, editor


def test_row_avoids_existing_object_as_one_group_and_commits_once():
    manager, data, editor = center_obstacle()
    scene = manager.scene
    before = scene.model_dump()
    data["region"]["side"] = "any"
    spec = ArrangementSpec.model_validate(data)
    result = editor.layout_result(spec, plan_arrangement(spec), scene)
    assert "layout_spacing_search_attempts=1" in result.assumptions
    assert any(s.startswith("layout_group_translation_xy_m=") for s in result.assumptions)
    assert scene.model_dump() == before
    manager.apply_patch(result.patch)
    ids = result.created_object_ids
    points = [SceneIndex(manager.scene).transform(i).position for i in ids]
    assert len(ids) == 3
    assert points[1][0]-points[0][0] == pytest.approx(points[2][0]-points[1][0])
    assert points[1][0] > points[0][0]
    assert points[0][1] == points[1][1] == points[2][1]
    assert manager.scene.objects[:2] == scene.objects
    assert manager.scene.scene_version == scene.scene_version + 1


def test_explicit_center_does_not_move_or_misreport_growing_spacing_as_capacity():
    manager, data, editor = center_obstacle()
    before = manager.scene.model_dump()
    data["region"]["side"] = "center"
    spec = ArrangementSpec.model_validate(data)
    with pytest.raises(ValueError, match="scene_layout_collision") as exc:
        editor.layout_result(spec, plan_arrangement(spec), manager.scene)
    detail = exc.value.issue.details
    assert detail["search_stopped_by"] == "scene_layout_capacity_exceeded"
    assert detail["conflict_object_ids"] == [manager.scene.objects[1].object_id_in_scene]
    assert detail["candidate_attempts"] > 1
    assert manager.scene.model_dump() == before


def test_move_to_occupied_center_identifies_source_and_blocker_without_editing():
    from robot_agent_brain.config import BrainConfig
    from robot_agent_brain.errors import BrainError
    from robot_agent_brain.scene.editor import SceneEditor
    from robot_agent_brain.scene.user_feedback import explain_issue
    from test_query_scene_continuity import supported_scene, set_transform, edit_plan
    config = BrainConfig()
    scene = supported_scene()
    set_transform(scene, 1, position=(0,0,.045))
    before = scene.model_dump()
    plan = edit_plan("move_relative", target="banana", reference="table",
                     relation="on", placement_hint="center")
    assets = config.load_assets()
    with pytest.raises(BrainError, match="scene_edit_layout_collision") as caught:
        SceneEditor(assets, prefer_edge_clearance=True).edit(plan, scene, defaults=config.load_defaults())
    issue = caught.value.issue
    explain_issue(issue, caught.value, scene, assets)
    assert issue.details["candidate_attempts"] == 1
    assert issue.details["rejected_by_reason"] == {"scene_edit_layout_collision":1}
    assert issue.details["reference_id"] == 0
    assert issue.details["object_id"] == 2
    assert issue.details["conflict_object_ids"] == [1]
    assert "物体 1" in issue.message and "包围盒" in issue.message
    assert scene.model_dump() == before
