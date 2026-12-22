"""Per-goal OLS hash verification. An unchanged catalog still has to prove its identity."""
import hashlib
import os
import sys

import pytest

from robot_agent_brain.adapters import final_models_library as ols


def _expected(path):
    sha = hashlib.sha256()
    for f in sorted(path.rglob("*")):
        if f.is_file() and ".git" not in f.parts:
            sha.update(f.relative_to(path).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return sha.hexdigest()


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "指令.json").write_text("版本 1", encoding="utf-8")
    (tmp_path / "link.obj").write_bytes(bytes(range(256)) * 8193)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ignore")
    return tmp_path


def test_verified_snapshot_is_per_task_not_per_service(monkeypatch, tree):
    checks = []
    original = ols._tree_sha256

    def digest(*args):
        checks.append(len(args[1]))
        return original(*args)

    monkeypatch.setattr(ols, "_tree_sha256", digest)
    expected = _expected(tree)
    with ols.task_asset_validation():
        ols._verified_tree(tree, expected, None)
        ols._verified_tree(tree, expected, None)
        with pytest.raises(ValueError, match="cache_tree_mismatch"):
            ols._verified_tree(tree, "forged", None)
        assert checks == ([2] if sys.platform.startswith("linux") else [2, 2, 2])
    n = len(checks)
    with ols.task_asset_validation():
        ols._verified_tree(tree, expected, None)
    ols._verified_tree(tree, expected, None)
    ols._verified_tree(tree, expected, None)
    assert len(checks) == n + 3
    assert ols._task_trees.get() is None


@pytest.mark.parametrize("change", ["add", "move", "replace", "equal_size", "delete"])
def test_invalidated_even_with_the_same_mtime(tree, change):
    target = tree / "models" / "指令.json"
    expected = _expected(tree)
    st = target.stat()
    with ols.task_asset_validation():
        ols._verified_tree(tree, expected, None)
        if change == "add":
            (tree / "new").write_bytes(b"")
        elif change == "delete":
            target.unlink()
        elif change == "move":
            target.rename(tree / "relocated")
        else:
            temp = tree / "replacement" if change == "replace" else target
            temp.write_text("版本 2", encoding="utf-8")
            if change == "replace":
                temp.replace(target)
            os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
            assert target.stat().st_size == st.st_size and target.stat().st_mtime_ns == st.st_mtime_ns
        with pytest.raises(ValueError, match="cache_tree_mismatch"):
            ols._verified_tree(tree, expected, None)
    assert ols._task_trees.get() is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux change-time shortcut")
def test_one_run_cannot_combine_two_valid_releases(tree):
    with pytest.raises(ValueError, match="asset_catalog_changed_during_task"):
        with ols.task_asset_validation():
            ols._verified_tree(tree, _expected(tree), None)
            (tree / "new").write_text("new asset")
            ols._verified_tree(tree, _expected(tree), None)
    assert ols._task_trees.get() is None
    with ols.task_asset_validation():
        ols._verified_tree(tree, _expected(tree), None)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux change-time shortcut")
def test_do_not_publish_a_snapshot_if_any_file_changes_during_hashing(tree, monkeypatch):
    original = ols._tree_sha256
    expected = _expected(tree)

    def changing_tree(*args):
        old = original(*args)
        (tree / "new").write_text("added concurrently")
        return old

    monkeypatch.setattr(ols, "_tree_sha256", changing_tree)
    with ols.task_asset_validation(), pytest.raises(ValueError, match="asset_catalog_changed_during_task"):
        ols._verified_tree(tree, expected, None)


def test_unsupported_filesystem_clock_uses_full_validation(tree, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(ols, "sys", SimpleNamespace(platform="win32"))
    with ols.task_asset_validation():
        assert ols._task_trees.get() is None
        ols._verified_tree(tree, _expected(tree), None)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux change-time shortcut")
def test_disappearing_ols_version_cannot_downgrade_to_metadata_free_fixture(tree):
    version = tree / "VERSION.txt"
    version.write_text("1.2.3\n")
    probe = object.__new__(ols.FinalModelsLibraryAdapter)
    probe.root = tree
    meta = dict(schema_version=2, source="ols_metadata", resource_version="1.2.3",
                asset_tree_sha256=_expected(tree), aabb_format="x+,x-,y+,y-,z+,z-")
    with ols.task_asset_validation():
        probe._validate_cache_metadata(meta, "cache.json")
        version.unlink()
        with pytest.raises(ValueError, match="asset_catalog_changed_during_task"):
            probe._validate_cache_metadata(meta, "cache.json")
