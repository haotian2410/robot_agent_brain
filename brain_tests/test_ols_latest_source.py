"""Compatibility checks for the latest local ObjectLibraryServer checkout."""
from pathlib import Path
import os
import json

import pytest

from robot_agent_brain.adapters.final_models_library import FinalModelsLibraryAdapter
from robot_agent_brain.adapters.ols_robot_assembly import OlsRobotAssemblyAdapter
from robot_agent_brain.config import BrainConfig
from robot_agent_brain.adapters.ols_index import editor_scene_file, index_by_id


OLS_ROOT = Path(os.environ["ROBOT_BRAIN_OLS_DATA_ROOT"]) if os.environ.get("ROBOT_BRAIN_OLS_DATA_ROOT") else None


@pytest.fixture
def latest_config():
    path = Path(__file__).parents[1] / "config" / "webeditor_ols_latest.json"
    if OLS_ROOT is None or not OLS_ROOT.is_dir():
        pytest.skip("latest local OLS checkout is not installed")
    return BrainConfig.load(path, overrides={"vision": False, "provider": "replay"})


def test_latest_ols_catalog_and_scene_names(latest_config):
    assets = latest_config.load_assets()
    assert len(assets.find_by_name("apple")) == 1
    assert assets.resolve("$LIBRARY_SERVER/1", asset_type="robot").semantic_name == "ur5"
    assert {scene.name for scene in assets._scenes} >= {
        "ur5_table_empty", "ur5_table_sorting", "piper_table_twist"
    }


def test_latest_add_defaults_do_not_reuse_another_models_id(latest_config):
    # OLS can reassign an old numeric key. A stale fallback would move or
    # create the wrong mesh even if the semantic output named the old asset.
    catalog = latest_config.load_assets()
    for key, ref in latest_config.default_scene_edit_assets.items():
        assert catalog.resolve(ref, asset_type="model").semantic_name == key, ref
        if any(not view.no_display for view in catalog.find_by_name(key)):
            assert not catalog.resolve(ref, asset_type="model").no_display


def test_new_instance_defaults_cannot_override_visible_or_requested_name():
    from types import SimpleNamespace
    from robot_agent_brain.scene.asset_resolver import AssetResolver

    # Even an old default reference must not pull a hidden model into a
    # newly bootstrapped scene. This does not remove it from existing scenes.
    models = [SimpleNamespace(semantic_name="tool", asset_type="model", metadata_ref=f"ref/{n}",
                              category="tool", no_display=n==0, tags=(), library_asset_id=n)
              for n in range(3)]
    pool = models[:2]
    catalog = SimpleNamespace(find_by_name=lambda name: pool)
    subject = SimpleNamespace(semantic_name='tool', category='tool', category_only=False, color=None, tags=[])
    resolver = AssetResolver(catalog, default_refs={"tool":"ref/0"})
    assert resolver.resolve(subject, allow_default=True).model is models[1]
    pool.append(models[2])
    with pytest.raises(ValueError, match="default_asset_invalid"):
        resolver.resolve(subject, allow_default=True)
    pool[:] = models[:1]
    with pytest.raises(ValueError, match="asset_missing"):
        resolver.resolve(subject, allow_default=True)


def test_ur5e_legacy_alias_resolves_latest_ur5(latest_config):
    assembly = OlsRobotAssemblyAdapter(latest_config.load_assets())
    assert assembly.resolve("ur5e_arm", role="arm").semantic_name == "ur5"
    assert assembly.resolve("ur5e", role="arm").semantic_name == "ur5"
    assert assembly.resolve("ur5", role="arm").semantic_name == "ur5"


def test_latest_config_points_at_current_ols_scene(latest_config):
    assert Path(latest_config.default_scene).is_file()
    assert Path(latest_config.default_scene).name == "ur5_table_empty.json"
    assert latest_config.editor_scene_manifests["ur5_table_empty"] == [0, 1, 2, 3, 4, 5, 6, 7]


def test_resolve_scene_by_unique_installed_title_not_client_path(tmp_path):
    folder = tmp_path / "scenes"
    folder.mkdir()
    keys = {1: "factory", 2: "workshop"}
    (folder / "scene_index.json").write_text(json.dumps({"by_id": keys}))
    for i, key in keys.items():
        (folder / str(i)).mkdir()
        (folder / str(i) / (key + ".json")).write_text(json.dumps({"scene_name":"old-name"}))
    assert editor_scene_file(tmp_path, {"factory":[]}, "old-name").stem == "factory"
    for unknown in ("old-name", "unregistered", "../../factory", "", None):
        with pytest.raises(ValueError, match="web_platform_profile_unsupported"):
            editor_scene_file(tmp_path, {"factory":[], "workshop":[]}, unknown)


def test_current_presets_protect_installed_assembly_and_lights_not_props(latest_config):
    manifests = latest_config.editor_scene_manifests
    index = index_by_id(json.loads((OLS_ROOT / "scenes/scene_index.json").read_text()))
    assert set(index.values()).issubset(manifests)
    for n, key in index.items():
        path = OLS_ROOT / "scenes" / str(n) / (key + ".json")
        doc = json.loads(path.read_text())
        assert editor_scene_file(OLS_ROOT, manifests, doc["scene_name"]) == path
        ids = {obj["object_id_in_scene"] for obj in doc["objects"]}
        assert set(manifests[key]) <= ids
        for obj in doc["objects"]:
            parts = {c["component_type"]:c["properties"] for c in obj["components"]}
            if "Light" in parts or "Camera" in parts or parts.get("MetadataRef", {}).get("type") == "robot":
                assert obj["object_id_in_scene"] in manifests[key]
            if parts.get("Semantic", {}).get("semantic_name", "").lower() in {"apple", "banana"}:
                assert obj["object_id_in_scene"] not in manifests[key]
