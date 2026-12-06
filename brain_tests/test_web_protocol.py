import json
from pathlib import Path
import pytest

pytest.importorskip("rfc8785", reason="optional web integration dependencies not installed")
from robot_agent_brain.adapters.ols_index import index_by_id
from robot_agent_brain.contracts.scene import SceneComponent, RobotDriverProperties
from robot_agent_brain.web.protocol import digest, validate_web_scene, StartTask
from robot_agent_brain.web.task_store import TaskStore
from test_query_scene_continuity import supported_scene


def task(scene=None):
    scene = scene or supported_scene()
    return StartTask(command="定位苹果",scene=scene,sessionID="s",clientRequestID="r",browserID="b",sceneDigest=digest(scene))


@pytest.mark.parametrize("language", ["zh-CN", "en-US"])
def test_start_task_accepts_supported_webeditor_language(language):
    scene = supported_scene()
    value = StartTask(command="定位苹果", scene=scene, sessionID="s", clientRequestID="r",
                      browserID="b", sceneDigest=digest(scene), language=language)
    assert value.language == language


def test_start_task_defaults_language_for_legacy_clients():
    assert task().language == "en-US"


def test_start_task_still_rejects_unknown_fields_and_languages():
    scene = supported_scene()
    fields = {"command": "定位苹果", "scene": scene, "sessionID": "s", "clientRequestID": "r",
              "browserID": "b", "sceneDigest": digest(scene)}
    with pytest.raises(ValueError, match="extra_forbidden"):
        StartTask(**(fields | {"unrecognized": True}))
    with pytest.raises(ValueError, match="literal_error"):
        StartTask(**(fields | {"language": "fr-FR"}))


def test_empty_renderer_preserves_raw_properties():
    component = SceneComponent(component_type="MeshRenderer", properties={})
    assert component.model_dump()["properties"] == {}
    from robot_agent_brain.scene.colors import ColorEvidenceResolver
    from robot_agent_brain.scene.component_access import SceneIndex
    from robot_agent_brain.config import BrainConfig
    scene = supported_scene()
    scene.objects[1].components.append(component)
    from types import SimpleNamespace
    assets = SimpleNamespace(resolve=lambda *args: SimpleNamespace(color_tags=("red",),tags=()))
    assert ColorEvidenceResolver(assets).matches("red", scene.objects[1], SceneIndex(scene))


def test_fixed_connect_joint_and_now_are_distinct_from_deployment():
    driver = RobotDriverProperties(joint_sequence=["drive"], available_connect_joints=["fixed_mount"],
        now_joint_positions_rad={"drive":.2})
    assert "now_joint_positions_rad" not in driver.deployment_configuration()
    assert driver.available_connect_joints == ["fixed_mount"]
    for value in ({"unknown":0}, {"drive":float("nan")}):
        with pytest.raises(ValueError):
            RobotDriverProperties(joint_sequence=["drive"], available_connect_joints=[],now_joint_positions_rad=value)


def test_digest_is_cross_language_jcs_not_python_float_serialization():
    assert digest({"x":1.,"y":1e-6}) == digest({"y":.000001,"x":1})
    assert digest({"x":1}) != digest({"x":"1"})


def test_uint32_rejects_not_truncates():
    scene = supported_scene()
    scene.scene_id = 2**32
    with pytest.raises(ValueError, match="uint32"):
        validate_web_scene(scene)


def test_typed_inventory_accepts_passive_model_driver_and_reports_model_joint():
    raw = {
        "scene_schema_version": 1, "scene_id": 1, "scene_version": 0,
        "scene_name": "passive-model", "objects": [{
                "object_id_in_scene": 1, "object_name_in_scene": "cabinet",
                "components": [
                    {"component_type": "Transform", "properties": {}},
                    {"component_type": "MetadataRef", "properties": {"path": "$LIBRARY_SERVER/28", "type": "model"}},
                {"component_type": "RobotDriver", "properties": {
                    "role": "passive", "joint_sequence": ["cabinet0132_door01"]}},
            ],
        }],
    }
    assert validate_web_scene(raw, {"model:28": {"joints": ["cabinet0132_door01"]}}).objects
    with pytest.raises(ValueError, match="model_28_joint_unknown:missing_joint"):
        validate_web_scene({**raw, "objects": [{**raw["objects"][0], "components": [
            raw["objects"][0]["components"][0],
            raw["objects"][0]["components"][1],
            {"component_type": "RobotDriver", "properties": {"role": "passive", "joint_sequence": ["missing_joint"]}},
        ]}]}, {"model:28": {"joints": ["cabinet0132_door01"]}})


def test_durable_tasks_idempotency_busy_restart(tmp_path):
    store = TaskStore(tmp_path / "tasks.db")
    session = store.activate("b")
    request = task().model_copy(update={"sessionID":session})
    row, fresh = store.submit(request)
    assert fresh and row["id"] > 0
    assert store.submit(request)[1] is False
    with pytest.raises(ValueError, match="idempotency_conflict"):
        store.submit(request.model_copy(update={"command":"other"}))
    with pytest.raises(ValueError, match="task_busy"):
        store.submit(request.model_copy(update={"clientRequestID":"next"}))
    store.update(row["id"], "进行中")
    store.close()
    store = TaskStore(tmp_path / "tasks.db")
    assert store.get(row["id"])["state"] == "service_restarted"
    assert store.binding(session)["uncertain"] == 1
    with pytest.raises(ValueError, match="reconciliation"):
        store.activate("b", session)
    new_session = store.activate("b")
    next_row, _ = store.submit(request.model_copy(update={"sessionID":new_session}))
    assert next_row["id"] > row["id"]
    store.close()


def test_all_ols_scenes_roundtrip_and_joint_inventory():
    from scripts.build_ols_geometry_cache import build
    from robot_agent_brain.config import BrainConfig
    from robot_agent_brain.scene.component_access import SceneIndex
    base = Path(__file__).resolve().parents[1]
    root = Path(BrainConfig.load(base / "config/webeditor.json").asset_library_root)
    if not root.is_dir():
        pytest.skip("configured external OLS data directory is unavailable")
    manifest = json.loads((base / "config/ols_1_0_8_latest_manifest.json").read_bytes())
    _, joints, *_ = build(root, manifest, manifest["library_commit"])
    active_scene = None
    for identifier, name in index_by_id(json.loads((root/'scenes/scene_index.json').read_text(encoding="utf-8"))).items():
        original = json.loads((root/'scenes'/str(identifier)/(name+'.json')).read_text(encoding="utf-8"))
        scene = validate_web_scene(original, joints)
        assert scene.raw_document() == original
        if active_scene is None and (arm_ids := SceneIndex(scene).arm_root_ids()):
            active_scene = scene, next(iter(arm_ids))
    assert active_scene is not None, "OLS presets contain no active robot"
    scene, arm = active_scene
    bad = scene.model_copy(deep=True)
    SceneIndex(bad).component(arm, "RobotDriver").properties["available_connect_joints"] = ["not_a_joint"]
    with pytest.raises(ValueError, match="urdf_joint_unknown"):
        validate_web_scene(bad, joints)


def test_only_one_service_owns_task_database(tmp_path):
    store = TaskStore(tmp_path/'tasks.db')
    with pytest.raises(ValueError,match="already_running"):
        TaskStore(tmp_path/'tasks.db')
    store.close()


def test_live_schema_requires_explicit_query_payload():
    from robot_agent_brain.models.task_understanding import task_understanding_wire_schema
    from jsonschema import Draft202012Validator
    schema = task_understanding_wire_schema()
    assert set(schema['required']) == set(schema['properties']) - {'initial_robot_asset'}
    payload = {"arm_usage":"unspecified","hold_constraints":[],"status":"accepted","turn_kind":"scene_query",
               "robot_setup_request":None,"entities":[],"operations":[],"relations":[]}
    assert list(Draft202012Validator(schema).iter_errors(payload))


def test_synthetic_contract_fixtures_match_wire_schema(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location('contract_export',Path(__file__).resolve().parents[1]/'scripts/export_webeditor_contract.py')
    module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    module.export(tmp_path)
    task = StartTask.model_validate_json((tmp_path/'start_task.json').read_text(encoding="utf-8"))
    assert digest(task.scene) == task.sceneDigest
    commit=json.loads((tmp_path/'commit_world.json').read_text(encoding="utf-8"))
    receipt=json.loads((tmp_path/'commit_receipt.json').read_text(encoding="utf-8"))
    assert receipt['sceneDigest']==digest(commit['scene'])
