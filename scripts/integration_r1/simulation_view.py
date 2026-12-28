"""Prepare an isolated, unmodified simulation executable plus its private render view.

The pinned control reads camera texture paths directly from its own services/
tree, independently of the ordinary request-local geometry catalog. Its bundled
OLS server also imports three sibling modules by their absolute names.
No source checkout or OLS service data is written through these paths.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

from robot_agent_brain.adapters.mujoco_textures import texture_view


def link(dst, src):
    if dst.is_symlink() and dst.resolve() == src.resolve():
        return
    if dst.exists() or dst.is_symlink():
        raise ValueError(f"not replacing existing deployment path {dst}")
    dst.symlink_to(src)


def overlay(runtime, source):
    """Convert material references for the local simulator only."""
    import tempfile

    local = runtime / "sim_assets"
    if (local / "camera-manifests.json").is_file():
        return local
    if local.exists():
        raise ValueError("incomplete simulation asset staging directory")
    root = source / "data"
    index = json.loads((root / "robots/robot_index.json").read_text())
    cameras = [
        i
        for i, label in index["category_en-US"].items()
        if label.split(".")[-1].casefold() in ("camera", "cameras")
    ]
    refs = [
        {
            "component_type": "MetadataRef",
            "properties": {"type": "robot", "path": f"$LIBRARY_SERVER/{i}"},
        }
        for i in cameras
    ]
    with tempfile.TemporaryDirectory(dir=runtime) as temp:
        stage = Path(temp) / "view"
        stage.mkdir()
        for item in source.iterdir():
            if item.name not in ("data", "__pycache__"):
                link(stage / item.name, item)
        rendered = texture_view(root, {"objects": [{"components": refs}]}, stage)
        changes = []
        if not rendered:
            link(stage / "data", root)
        else:
            rendered.rename(stage / "data")
            for number in cameras:
                folder = stage / "data/robots" / number
                if folder.is_symlink():
                    continue
                for manifest in folder.glob("*_files.json"):
                    body = json.loads(manifest.read_text())
                    new_refs = []
                    for ref in body.get("reference", []):
                        if Path(ref).suffix.lower() in (".jpg", ".jpeg"):
                            generated = (folder / (ref + ".png")).resolve()
                            if (
                                not generated.is_relative_to(folder)
                                or not generated.is_file()
                            ):
                                raise ValueError("camera render file missing")
                            changes.append(
                                {
                                    "robot": number,
                                    "original": ref,
                                    "runtime": ref + ".png",
                                }
                            )
                            ref += ".png"
                        new_refs.append(ref)
                    body["reference"] = new_refs
                    manifest.write_text(
                        json.dumps(body, ensure_ascii=False, indent=2) + "\n"
                    )
        (stage / "camera-manifests.json").write_text(
            json.dumps(changes, indent=2) + "\n"
        )
        stage.rename(local)
    return local


def prepare(run):
    repo = Path(__file__).resolve().parents[2]
    if not run.is_relative_to(repo / "var/integration-r1"):
        raise ValueError("expected a Brain integration run directory")
    runtime = repo / "var/runtime-411r1"
    source = run / "stack/ols-live"
    for name, sub in (("control", "ctrl"), ("link", "link")):
        origin = (repo.parent / ("robot_agent_" + name)).resolve()
        target = runtime / sub
        if target.is_symlink():
            raise ValueError("a simulation runtime may not refer to a source checkout")
        if not target.exists():
            target.mkdir(parents=True)
            subprocess.run(
                [
                    "rsync",
                    "-a",
                    "--exclude=.git",
                    "--exclude=.pytest_cache",
                    "--exclude=__pycache__",
                    "--exclude=.cache",
                    "--exclude=/logs/",
                    "--exclude=/requests/",
                    str(origin) + "/",
                    str(target) + "/",
                ],
                check=True,
            )
    for module in ("xauth_client", "content_version", "oss_link"):
        link(runtime / "link" / (module + ".py"), source / (module + ".py"))
    view = overlay(runtime, source)
    mount = runtime / "ObjectLibraryServer"
    if mount.is_symlink() and mount.resolve() == source:
        staged = runtime / ".next-asset-root"
        link(staged, view)
        os.replace(staged, mount)
    else:
        link(mount, view)
    assert (runtime / "ctrl/services/object_library_server").resolve() == view
    for name in ("accept", "live"):
        file = run / name / "execution.json"
        settings = json.loads(file.read_text())
        if not (
            Path(settings["execution_workspace_root"]).parent == run / name
            and settings.get("execution_backend", "mujoco") == "mujoco"
            and settings["execution_enabled"]
        ):
            raise ValueError("expected isolated simulation profile")
        settings.update(
            execution_link_root=str(runtime / "link"),
            execution_control_root=str(runtime / "ctrl"),
        )
        file.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    print(view)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    prepare(parser.parse_args().run.resolve())
