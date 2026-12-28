"""Local OLS capabilities. Policy is shared by the fast compiler and both full-model controls."""

from pathlib import Path

from robot_agent_brain.errors import BrainError
from robot_agent_brain.web.assets import index_by_id

from .util import digest, read

UNSUPPORTED = "capability_recolor_unsupported"


def renderable(row):
    props = {
        c["component_type"]: c.get("properties", {}) for c in row.get("components", [])
    }
    ref = props.get("MetadataRef", {})
    path = ref.get("path") if ref.get("type") == "model" else None
    return path, props.get("MeshRenderer", {}).get("forceOverrideColor")


class ColorPolicy:
    """Only an explicit false forbids color overrides. Existing appearances survive unrelated edits."""

    def __init__(self, root):
        folder = Path(root) / "models"
        rows = index_by_id(read(folder / "model_index.json"))
        self.models = {}
        for key, name in rows.items():
            path = folder / str(key) / f"{name}.json"
            data = read(path)["semantic_properties"]
            if int(data["object_id"]) != key:
                raise ValueError("ols_asset_identity_mismatch")
            self.models[f"$LIBRARY_SERVER/{key}"] = {
                "name": name,
                "recolorable": data.get("recolorable"),
                "sha256": digest(path.read_bytes()),
            }

    def capability(self, path):
        return self.models.get(path, {}).get("recolorable")

    def require(self, path, obj=None):
        if self.capability(path) is not False:
            return
        raise BrainError(
            UNSUPPORTED,
            "scene_edit",
            f"OLS 资产 {self.models[path]['name']}（{path}）不支持改色，未修改场景。",
            asset=path,
            object_id_in_scene=obj,
            retryable=False,
        )

    def publication(self, before, after):
        """Last fence also covers scene initialization, layout and alternate submission paths."""
        base = {r["object_id_in_scene"]: renderable(r) for r in before["objects"]}
        for row in after["objects"]:
            key = row["object_id_in_scene"]
            path, value = renderable(row)
            if value is not None and base.get(key) != (path, value):
                self.require(path, key)
