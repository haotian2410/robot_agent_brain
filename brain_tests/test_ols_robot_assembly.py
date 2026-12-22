import json
from pathlib import Path
import os
from types import SimpleNamespace

import pytest

from robot_agent_brain.adapters.final_models_library import FinalModelsLibraryAdapter
from robot_agent_brain.adapters.ols_robot_assembly import OlsRobotAssemblyAdapter
from robot_agent_brain.contracts.scene import SceneConfig, SceneSnapshot, parse_scene_document
from robot_agent_brain.session.brain_session import BrainSession
from robot_agent_brain.scene.component_access import SceneIndex


OLS_DATA = Path(os.environ["ROBOT_BRAIN_OLS_DATA_ROOT"]) if os.environ.get("ROBOT_BRAIN_OLS_DATA_ROOT") else None


class _Platform:
    def __init__(self):
        self.scene = None
        self.next_object_id = 0

    def load_scene(self, scene, *, change_kind="scene_edit"):
        self.scene = scene
        self.next_object_id = max((item.object_id_in_scene for item in scene.objects), default=-1) + 1
        return SceneSnapshot(scene_id=scene.scene_id, scene_version=scene.scene_version,
                             scene_sub_version=scene.scene_sub_version)

    def adopt(self, scene):
        return self.load_scene(scene)


@pytest.fixture
def adapter():
    if OLS_DATA is None or not OLS_DATA.is_dir():
        pytest.skip("OLS 1.0.8 runtime assets are not installed")
    return OlsRobotAssemblyAdapter(FinalModelsLibraryAdapter(OLS_DATA))


def _empty_scene_path():
    for name in ("ur5e_table_empty.json", "ur5_table_empty.json"):
        path = OLS_DATA / "scenes/1" / name
        if path.is_file():
            return path
    raise AssertionError("OLS empty scene fixture is missing")


def _installed_empty_scene():
    # Real OLS files have a multilingual envelope and an arm manifest. Load
    # them using the same lossless import boundary as a Gateway request.
    source = json.loads(_empty_scene_path().read_text(encoding="utf-8"))
    scene = parse_scene_document(source).view
    assert scene.raw_document() == source
    return scene


def test_ols_catalog_classifies_arm_gripper_and_camera(adapter):
    catalog = {item["semantic_name"]: item for item in adapter.catalog()}
    assert catalog.get("ur5e_arm", catalog.get("ur5"))["role"] == "arm"
    assert catalog["piper"]["role"] == "arm"
    assert catalog["robotiq_2f140"]["role"] == "gripper"
    assert catalog["d455"]["role"] == "camera"


def test_platform_rebind_preserves_ids_and_increments_only_subversion(adapter):
    scene = _installed_empty_scene()
    platform = _Platform()
    session = BrainSession(scene, SimpleNamespace(robot="ur5e"), platform)
    session.robot_assembly_adapter = adapter
    session.platform_object_ids = {item.object_id_in_scene for item in scene.objects}
    candidate, binding = adapter.rebind_scene(
        scene, robot_asset="piper", gripper_asset="robotiq_2f140", camera_asset="d455"
    )

    assert session.accept_browser_scene(
        candidate, platform_object_ids=session.platform_object_ids, change_kind="platform_rebind"
    ) is True
    assert session.scene.scene_id == scene.scene_id
    assert session.scene.scene_version == scene.scene_version
    assert session.scene.scene_sub_version == scene.scene_sub_version + 1
    assert {item.object_id_in_scene for item in session.scene.objects} == {
        item.object_id_in_scene for item in scene.objects
    } - {6}  # Piper's OLS scene_one_arm declares no pedestal
    assert (session.robot_asset, session.gripper_asset, session.camera_asset) == (
        "piper", "robotiq_2f140", "d455"
    )
    # The gate asks "is this exactly one arm whose driver matches OLS", not
    # "is this a UR5"; Piper's own URDF reaches the control runtime either way.
    assert session.execution_capability == "supported"
    assert 6 not in session.platform_object_ids  # Piper has no pedestal in OLS 1.0.8
    assert binding["asset_revision"]


def test_normal_scene_edit_cannot_replace_platform_metadata(adapter):
    scene = _installed_empty_scene()
    candidate, _ = adapter.rebind_scene(scene, robot_asset="piper")
    platform = _Platform()
    session = BrainSession(scene, SimpleNamespace(robot="ur5e"), platform)
    session.robot_assembly_adapter = adapter
    session.platform_object_ids = {item.object_id_in_scene for item in scene.objects}
    with pytest.raises(ValueError, match="scene_platform_manifest_invalid"):
        session.accept_browser_scene(candidate, platform_object_ids=session.platform_object_ids,
                                     change_kind="scene_edit")


def test_camera_only_rebind_does_not_reposition_arm_or_remove_pedestal(adapter):
    scene = _installed_empty_scene()
    candidate, _ = adapter.rebind_scene(scene, camera_asset="d455")
    before = {item.object_id_in_scene: item for item in scene.objects}
    after = {item.object_id_in_scene: item for item in candidate.objects}
    assert after.keys() == before.keys()
    assert next(item for item in after[2].components if item.component_type == "Transform").model_dump(mode="json") == next(item for item in before[2].components if item.component_type == "Transform").model_dump(mode="json")
    assert next(item for item in after[6].components if item.component_type == "MetadataRef").properties["path"] == "$LIBRARY_SERVER/4"


def test_robot_collision_profile_is_carried_into_scene_for_control(adapter):
    """A scene authored by WebEditor without RobotModelRef gets the
    robot-specific collision hint before it reaches the control bridge."""
    raw = {
        "scene_schema_version": 1, "scene_id": 77, "scene_version": 1,
        "scene_name": "nero_fixture", "objects": [{
            "object_id_in_scene": 2, "object_name_in_scene": "object_2",
            "components": [
                {"component_type": "Transform", "properties": {
                    "position": [0, 0, 0], "quaternion_xyzw": [0, 0, 0, 1],
                    "scale": [1, 1, 1], "parent": None}},
                {"component_type": "MetadataRef", "properties": {
                    "path": "$LIBRARY_SERVER/9", "type": "robot"}},
                {"component_type": "RobotDriver", "properties": {
                    "joint_sequence": ["joint1"], "joint_limits": {"joint1": [-1, 1]},
                    "role": "arm"}},
                {"component_type": "Semantic", "properties": {
                    "semantic_name": "Nero机械臂", "category": "robot", "support": None}},
            ],
        }],
    }
    scene = SceneConfig.model_validate(raw)
    scene._raw_document = raw
    configured = OlsRobotAssemblyAdapter(adapter.assets, {
        "robot:9": {"collision_geometry": {"link_overrides": {
            "link5": {"max_convex_hulls": 32, "max_vertices": 256,
                       "max_input_faces": 6000, "threshold": 0.03}}}}
    })
    candidate, info = configured.ensure_scene_robot_config(scene)
    assert info["changed"] is True
    ref = SceneIndex(candidate).component(2, "RobotModelRef")
    assert ref is not None
    assert ref.properties["collision_geometry"]["link_overrides"]["link5"]["max_convex_hulls"] == 32
