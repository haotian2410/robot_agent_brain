"""Grounded access prerequisites consume feedback, never the language of a prior plan."""
from types import SimpleNamespace
import pytest

from robot_agent_brain.contracts.scene import SceneComponent, SceneConfig
from robot_agent_brain.contracts.task_intent import Operation
from robot_agent_brain.planning.atomic_planner import resolve_access_goals
from robot_agent_brain.scene.component_access import measured_open
from test_atomic_plan_validator import placement_task
from test_component_runtime import object_


def fixture(tmp_path, position, *, hinge=False):
    name = "pivot" if hinge else "slide"
    joint_type = "revolute" if hinge else "prismatic"
    limits = [-1.5,0.] if hinge else [0.,.25]
    path = tmp_path/"asset.urdf"
    path.write_text(f'<robot name="unit"><joint type="{joint_type}" name="{name}">'
                    '<child link="panel"/></joint></robot>')
    assets = SimpleNamespace(resolve=lambda *a, **kw: SimpleNamespace(metadata_path=path.with_suffix(".json")))
    task = placement_task()
    target = next(e.scene_object_id for e in task.entities if e.entity_id == "b")
    box = object_(target, "unit", category="articulated_object", metadata_ref="$LIBRARY_SERVER/77")
    driver = dict(role="passive",joint_sequence={"unit":[name]},joint_limits={name:limits})
    if position is not None:
        driver["now_joint_positions_rad"] = {name:position}
    box.components.append(SceneComponent(component_type="RobotDriver",properties=driver))
    scene = SceneConfig(scene_schema_version=1,scene_id=1,scene_version=1,scene_name="Test",objects=[box])
    put = task.operations[0].model_copy(update={"operation_id":"op-2","depends_on":["op-1"]})
    task.operations = [Operation(operation_id="op-1", task_type="open", target="b"), put]
    return task, scene, assets


@pytest.mark.parametrize("position,hinge,skip", [
    (.17,False,True), (-1.45,True,True), (0.,True,False), (0.,False,False),
    (None,False,False), (.000001,False,False)])
def test_only_observed_open_owner_removes_an_access_prerequisite(tmp_path, position, hinge, skip):
    task, scene, assets = fixture(tmp_path,position,hinge=hinge)
    original = task.model_dump(), scene.model_dump()
    output, audit = resolve_access_goals(task,scene,assets)
    assert bool(audit) == skip
    assert output.operations == task.operations or skip
    if skip:
        assert audit[0]["basis"] == "observed" and audit[0]["current"] == position
        assert len(output.operations) == 1 and output.operations[0].operation_id == "op-2"
        assert output.operations[0].depends_on == []
    assert (task.model_dump(),scene.model_dump()) == original


def test_a_planned_close_shadows_the_start_and_explicit_strokes_are_not_optional(tmp_path):
    task, scene, assets = fixture(tmp_path,.18)
    opening, put = task.operations
    task.operations[0] = opening.model_copy(update={"distance_m":.02})
    assert not resolve_access_goals(task,scene,assets)[1]
    task.operations = [opening]
    assert not resolve_access_goals(task,scene,assets)[1]
    task.operations = [Operation(operation_id="op-close",task_type="close",target="b"),
                       opening.model_copy(update={"depends_on":["op-close"]}),put]
    assert not resolve_access_goals(task,scene,assets)[1]


def test_two_transfers_keep_one_open_and_preserve_command_dependencies(tmp_path):
    task, scene, assets = fixture(tmp_path,None)
    opening, put = task.operations
    task.operations += [opening.model_copy(update={"operation_id":"op-3","depends_on":["op-2"]}),
                        put.model_copy(update={"operation_id":"op-4","depends_on":["op-3"]})]
    result, audit = resolve_access_goals(task,scene,assets)
    assert [op.operation_id for op in result.operations] == ["op-1","op-2","op-4"]
    assert result.operations[-1].depends_on == ["op-2"]
    assert audit[0]["basis"] == "preceding_open"
    assert measured_open(.21,(-.3,.3)) is None
    assert measured_open(.4,(0.,.3)) is None
