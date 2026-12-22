"""Read-only adapter for the final_models models/robots namespace."""
import hashlib
import json
import re
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from ..perf_trace import timed, span

from .ols_index import index_by_id
from ..contracts.asset_library import AssetGeometry, BrainAssetView, geometry_from_ols_aabb
from ..contracts.asset_catalog import AssetCatalogSnapshot, CatalogAsset, CatalogScene
from ..scene.colors import color_tags


_task_trees: ContextVar[dict | None] = ContextVar("ols_verified_task_trees", default=None)


@contextmanager
def task_asset_validation():
    """One verification scope per incoming task, never per process or session.

    Only use the shortcut on Linux, where inode change time is available
    separately from the user-controlled modification time. Other systems and
    out-of-band probes continue to read every byte on every refresh.
    """
    token = _task_trees.set({} if sys.platform.startswith("linux") else None)
    try:
        yield
    finally:
        _task_trees.reset(token)


def _asset_files(root):
    excluded = {".git", ".hg", ".svn"}
    return sorted(item for item in root.rglob("*")
                  if not excluded.intersection(item.parts) and item.is_file())


def _file_states(files):
    # Include paths for moves, inode for atomic replacement and ctime for
    # same-size writes followed by an explicit restoration of the old mtime.
    return tuple((item, st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                 for item in files for st in (item.stat(),))


def _tree_sha256(root, files):
    digest = hashlib.sha256()
    total = 0
    for item in files:
        digest.update(item.relative_to(root).as_posix().encode("utf-8") + b"\0")
        with item.open("rb") as handle:
            while data := handle.read(1024 * 1024):
                digest.update(data)
                total += len(data)
        digest.update(b"\0")
    return digest.hexdigest(), total


def _verified_tree(root, expected, timing):
    """Verify the same catalog at each step, including the cache's own claim."""
    scope = _task_trees.get()
    files = _asset_files(root)
    states = _file_states(files) if scope is not None else None
    previous = scope.get(root) if scope is not None else None
    reuse = previous is not None and previous[0] == states
    if reuse:
        actual, total = previous[1], 0
    else:
        actual, total = _tree_sha256(root, files)
    if timing is not None:
        timing.annotate(file_count=len(files), total_bytes=total, task_reuse=reuse)
    if actual != expected:
        raise ValueError("asset_geometry_cache_tree_mismatch")
    if scope is not None and not reuse:
        if (previous is not None and previous[1] != actual) or states != _file_states(_asset_files(root)):
            # Do not combine two valid but different asset releases mid-goal.
            raise ValueError("asset_catalog_changed_during_task")
        scope[root] = states, actual


class FinalModelsLibraryAdapter:
    demo_assets = False
    supports_features = True
    typed_namespaces = True

    def __init__(self, root, geometry_cache=None, category_index=None, *, library_ref_prefix="$LIBRARY_SERVER/"):
        self.root = Path(root).resolve()
        self.geometry_cache_path = str(Path(geometry_cache).resolve()) if geometry_cache else None
        self.category_index_path = str(Path(category_index).resolve()) if category_index else None
        self.prefix = library_ref_prefix
        if not self.prefix.endswith("/"):
            raise ValueError("library_ref_prefix_invalid")
        self._assets = {}
        self._scenes = []
        scene_index_path = self.root / "scenes" / "scene_index.json"
        if scene_index_path.is_file():
            for identifier, name in index_by_id(
                    json.loads(scene_index_path.read_text(encoding="utf-8"))).items():
                self._scenes.append(CatalogScene(
                    scene_key=f"scene:{identifier}", name=name, display_name=name))
        cache, cache_metadata = self._load_geometry_cache(geometry_cache)
        self._validate_cache_metadata(cache_metadata, geometry_cache)
        self.geometry_cache_metadata = cache_metadata
        categories = json.loads(Path(category_index).read_text(encoding="utf-8")) if category_index else {}
        self.categories_available = category_index is not None
        self._passive_mechanism_keys = set()
        for kind in ("model", "robot"):
            index = json.loads((self.root / ("models" if kind == "model" else "robots") /
                                ("model_index.json" if kind == "model" else "robot_index.json")).read_text(encoding="utf-8"))
            index_categories = index.get("category", {})
            for identifier, name in index["by_id"].items():
                identifier = int(identifier)
                directory = self.root / ("models" if kind == "model" else "robots") / str(identifier)
                metadata = directory / f"{name}.json"
                data = json.loads(metadata.read_text(encoding="utf-8"))
                semantic = data["semantic_properties"]
                if type(semantic.get("object_id")) is not int or semantic["object_id"] != identifier:
                    raise ValueError(f"asset_metadata_identity_mismatch: {kind}/{identifier}")
                label = semantic.get("object_name")
                if not isinstance(label, str) or not label.strip() or kind == "model" and label != name:
                    raise ValueError(f"asset_metadata_name_mismatch: {kind}/{identifier}")
                key = f"{kind}:{identifier}"
                metadata_geometry = None
                raw_aabb = data.get("geometric_properties", {}).get("AABB")
                if isinstance(raw_aabb, list) and len(raw_aabb) == 6:
                    metadata_geometry = geometry_from_ols_aabb(raw_aabb)
                if metadata_geometry is not None:
                    # The OLS document is authoritative.  A supplied cache is
                    # only a derived validation artifact; refusing stale data
                    # prevents an old asset package from silently supplying
                    # bounds for a newer one.
                    if key in cache and AssetGeometry.model_validate(cache[key]) != metadata_geometry:
                        raise ValueError(f"asset_geometry_cache_mismatch:{key}")
                    geometry = metadata_geometry
                else:
                    if key not in cache:
                        raise ValueError(f"asset_geometry_missing:{key}")
                    geometry = AssetGeometry.model_validate(cache[key])
                tags = tuple(tag.strip().casefold() for tag in semantic.get("tag", "").split(",") if tag.strip())
                # Passive joints restrict actuation, not scene instantiation.
                # SceneEditor adds the model without a RobotDriver component.
                passive_mechanism = kind == "model" and "robot_driver" in data
                if passive_mechanism:
                    self._passive_mechanism_keys.add(key)
                # Localised display labels are matching evidence, never primary
                # keys. Keep the library object_name and metadata reference.
                display_name_chinese = semantic.get("object_name_zh-CN") or semantic.get("object_name_Chinese")
                display_name_english = semantic.get("object_name_en-US")
                can_place = semantic.get("can_place", True)
                placement_quat_raw = data.get("geometric_properties", {}).get("placement_quaternion_xyzw")
                no_display = index.get("no_display", {}).get(str(identifier), False)
                view = BrainAssetView(
                    **geometry.model_dump(), library_asset_id=identifier,
                    metadata_ref=f"{self.prefix}{identifier}", semantic_name=name,
                    metadata_path=str(metadata), asset_type=kind,
                    is_table=kind == "model" and semantic.get("is_table") is True,
                    tags=tags, color_tags=color_tags(tags), scalable=semantic.get("scalable"),
                    scale_range=data.get("physical_properties", {}).get("scale"),
                    category=(categories.get(key) or categories.get(str(identifier))
                              or index_categories.get(str(identifier))),
                    physical_properties=data.get("physical_properties", {}),
                    grasp_properties=data.get("grasp_properties", {}),
                    display_name_chinese=display_name_chinese,
                    display_name_english=display_name_english,
                    can_place=can_place,
                    placement_quaternion_xyzw=placement_quat_raw,
                    no_display=no_display,
                )
                self._assets[key] = view

    @timed("ols.refresh", component="brain.adapters")
    def refresh_from_source(self) -> bool:
        """Atomically reload the read-only OLS index and metadata.

        OLS is allowed to publish a new catalog while Brain stays up.  The
        previous implementation only re-hashed the adapter's in-memory maps,
        so a newly added model could never reach the next turn.  Build a new
        adapter first; only replace this instance after every identity,
        geometry-cache and metadata check succeeds.
        """
        aliases = getattr(self, "catalog_aliases", {})
        fresh = type(self)(self.root, self.geometry_cache_path,
                           self.category_index_path, library_ref_prefix=self.prefix)
        fresh.catalog_aliases = dict(aliases)
        before = self.catalog_snapshot(aliases=aliases).revision
        after = fresh.catalog_snapshot(aliases=aliases).revision
        if before == after:
            return False
        # Publish the complete state with one instance-dict replacement.  Do
        # not clear/update ``self.__dict__`` in two steps: callers refresh the
        # catalog at turn boundaries while other readers may still hold a
        # reference to this adapter.  A clear followed by an update exposes a
        # transient empty/partially populated catalog and can make a concurrent
        # lookup report a spurious missing asset.  ``fresh`` has already passed
        # all constructor validation, so constructing the replacement mapping
        # cannot leave this adapter partially mutated if validation failed.
        new_state = dict(fresh.__dict__)
        new_state["catalog_aliases"] = dict(aliases)
        self.__dict__ = new_state
        return True

    @staticmethod
    def _load_geometry_cache(path):
        if path is None:
            return {}, {}
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("asset_geometry_cache_invalid")
        metadata = raw.get("__metadata__", {})
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise ValueError("asset_geometry_cache_metadata_invalid")
        return {key: value for key, value in raw.items() if key != "__metadata__"}, metadata

    @timed("ols.cache_hash", component="brain.adapters")
    def _validate_cache_metadata(self, metadata, path):
        """Reject a derived cache from another OLS package.

        Small in-memory fixtures intentionally omit the metadata block.  Real
        OLS roots publish VERSION.txt and must use the metadata-only cache
        generated by ``build_ols_geometry_cache.py``; otherwise a stale old
        package could silently provide dimensions for a new one.
        """
        version_path = self.root / "VERSION.txt"
        if not version_path.is_file():
            if self.root in (_task_trees.get() or {}):
                raise ValueError("asset_catalog_changed_during_task")
            return
        # OLS metadata is authoritative and is sufficient on its own.  A
        # cache is optional; when present it is checked as a derived artifact.
        if path is None:
            return
        required = {"schema_version", "source", "resource_version", "asset_tree_sha256", "aabb_format"}
        if not required <= set(metadata):
            raise ValueError("asset_geometry_cache_metadata_invalid")
        if metadata.get("source") != "ols_metadata" or metadata.get("aabb_format") != "x+,x-,y+,y-,z+,z-":
            raise ValueError("asset_geometry_cache_source_invalid")
        resource_version = version_path.read_text(encoding="utf-8").splitlines()[0].strip()
        if metadata.get("resource_version") != resource_version:
            raise ValueError("asset_geometry_cache_version_mismatch")
        with span("ols.cache_hash.files", source="adapters/final_models_library.py:_validate_cache_metadata") as timing:
            _verified_tree(self.root, metadata.get("asset_tree_sha256"), timing)

    def resolve(self, metadata_ref, asset_type=None):
        match = re.fullmatch(re.escape(self.prefix) + r"(0|[1-9][0-9]*)", metadata_ref or "")
        if match is None:
            raise ValueError("metadata_ref_invalid: " + str(metadata_ref))
        identifier = int(match.group(1))
        matches = [view for key, view in self._assets.items() if view.library_asset_id == identifier]
        if asset_type is not None:
            matches = [view for view in matches if view.asset_type == asset_type]
        if len(matches) != 1:
            raise ValueError("metadata_ref_type_required_or_unknown: " + str(metadata_ref))
        return matches[0].model_copy(deep=True)

    def find_by_name(self, semantic_name):
        name = semantic_name.strip().casefold()
        return [view.model_copy(deep=True) for view in self._assets.values() if view.semantic_name.casefold() == name]

    def find_by_category(self, category):
        if not self.categories_available:
            raise ValueError("asset_category_unavailable")
        value = category.strip().casefold()
        return [view.model_copy(deep=True) for view in self._assets.values()
                if view.category and view.category.casefold() == value]

    def find_by_tag(self, tag, *, asset_type="model"):
        value = tag.strip().casefold()
        return [view.model_copy(deep=True) for view in self._assets.values()
                if view.asset_type == asset_type and value in view.tags]

    def find_by_tag_overlap(self, entity_tags):
        """Return all models scored by tag overlap, descending.

        Each result is a (view, overlap_count) tuple.  Only models with
        overlap > 0 are returned.  no_display assets are excluded.
        """
        from ..scene.asset_features import tag_overlap_score
        scored = []
        for view in self._assets.values():
            if view.no_display or view.asset_type != "model":
                continue
            score = tag_overlap_score(view, entity_tags)
            if score > 0:
                scored.append((view.model_copy(deep=True), score))
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored

    def configuration_payload(self):
        return {"library_ref_prefix": self.prefix, "assets": [
            view.model_dump(mode="json", exclude={"metadata_path", "physical_properties", "grasp_properties"})
            for view in sorted(self._assets.values(), key=lambda item: (item.asset_type, item.library_asset_id))],
                "geometry_cache_metadata": self.geometry_cache_metadata}

    def catalog_snapshot(self, *, aliases=None, registered_profiles=None) -> AssetCatalogSnapshot:
        """Expose the complete read-only OLS directory without private state access."""
        # A live catalog may carry configured human-language aliases (for
        # example ``杯子``/``cup`` for a mug-only OLS package).  They are data
        # attached to this exact catalog revision, not a global replacement
        # rule.  If a future package contains a canonical ``cup`` asset, the
        # canonical token is reserved and must not remain an alias of ``mug``.
        configured_aliases = getattr(self, "catalog_aliases", {}) if aliases is None else aliases
        alias_map = {str(k).casefold(): str(v).casefold()
                     for k, v in (configured_aliases or {}).items()}
        models, robots = [], []
        visible_assets = [view for view in self._assets.values() if not view.no_display]
        canonical_names = {view.semantic_name.casefold() for view in visible_assets}
        for view in sorted(visible_assets, key=lambda item: (item.asset_type, item.library_asset_id)):
            aliases_for_name = tuple(sorted({key for key, value in alias_map.items()
                                               if value == view.semantic_name.casefold()
                                               and key not in canonical_names}))
            passive_mechanism = f"{view.asset_type}:{view.library_asset_id}" in self._passive_mechanism_keys
            item = CatalogAsset(
                asset_key=f"{view.asset_type}:{view.library_asset_id}", name=view.semantic_name,
                display_name=view.display_name_english or view.semantic_name,
                display_name_chinese=view.display_name_chinese,
                aliases=aliases_for_name,
                tags=tuple(view.tags), category=view.category, asset_type=view.asset_type,
                metadata_ref=view.metadata_ref,
                selectable_for_add=(view.asset_type == "model"),
                availability_reason=("passive_scene_model" if passive_mechanism
                                     else (None if view.asset_type == "model" else "robot_platform_only")),
                scalable=view.scalable, scale_range=view.scale_range,
                can_place=view.can_place)
            (models if view.asset_type == "model" else robots).append(item)
        return AssetCatalogSnapshot.from_items(models, robots, scenes=self._scenes,
                                               registered_profiles=registered_profiles or ())

    def robot_assembly_catalog(self, registered_profiles=()):
        """Return OLS robot/attachment/camera roles for the live prompt."""
        from .ols_robot_assembly import OlsRobotAssemblyAdapter
        adapter = OlsRobotAssemblyAdapter(self)
        values = adapter.catalog(registered_profiles)
        canonical = {item.semantic_name.casefold() for item in adapter._items.values()}
        aliases = getattr(self, "catalog_aliases", {}) or {}
        for value in values:
            value["aliases"] = sorted({str(key) for key, target in aliases.items()
                                        if str(target).casefold() == str(value["semantic_name"]).casefold()
                                        and str(key).casefold() not in canonical})
        return values
