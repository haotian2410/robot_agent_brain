"""Application orchestration shared by APIs and terminal clients. Export only."""
import time
import uuid
import json
import re
import traceback
from .planning.scene_arm_tasks import dual_bindings
from pathlib import Path
from pydantic import ValidationError
from .config import BrainConfig
from .pipeline import BrainPipeline
from .session.brain_session import BrainSession
from .session.store import SessionStore
from .scene.bootstrapper import SceneBootstrapper
from .scene.editor import SceneEditor
from .scene.scene_layout import SceneLayoutPolicy
from .scene.layout_geometry import SceneLayoutGeometryRegistry
from .adapters.local_scene_platform import LocalScenePlatform
from .adapters.scene_file_codec import SceneFileCodec
from .adapters.artifact_writer import ArtifactWriter, safe_identifier
from .adapters.ols_robot_assembly import OlsRobotAssemblyAdapter, normalize_robot_platform_name
from .contracts.run_report import BrainRunReport
from .contracts.turn import TurnStatus
from .errors import BrainIssue, BrainError
from .models.qwen_http import QwenHTTPProvider, QwenProviderError
from .diagnostics import configuration_summary, fingerprint, redact


class BrainApplication:
    def __init__(self, config=None, *, provider=None, platform_factory=LocalScenePlatform,
                 control_skill_contract=None):
        # Explicit adapter-supplied planning snapshot, never inferred from
        # skill.md, an LLM response or a RobotProfile. This is not dispatch
        # permission: the live execution adapter must separately negotiate v4.
        from .contracts.control_skill_contract import ControlSkillContract
        config = config or BrainConfig.load()
        if control_skill_contract is None and config.control_skill_contract_path:
            control_skill_contract = json.loads(Path(config.control_skill_contract_path).read_text(encoding="utf-8"))
        contract_snapshot = (None if control_skill_contract is None else
            ControlSkillContract.model_validate(
                control_skill_contract.model_dump(mode="json")
                if isinstance(control_skill_contract, ControlSkillContract)
                else control_skill_contract).model_copy(deep=True))
        self.config = config or BrainConfig.load()
        # RobotProfile remains the explicit dual-arm/deployment manifest.  For
        # single-arm execution the control runtime owns IK and collision, so
        # Brain must advertise every OLS arm asset instead of treating the
        # configured default as the only executable platform.
        self.registered_profile_ids = set(self.config.robot_profiles.profiles)
        self.assets = self.config.load_assets()
        self.robot_assembly = OlsRobotAssemblyAdapter(self.assets, self.config.robot_collision_profiles)
        supported_single_arm = {"ur5", "ur10", "nero", "piper"}
        self.registered_profile_ids.update(
            item["semantic_name"] for item in self.robot_assembly.catalog()
            if item.get("role") == "arm"
            and normalize_robot_platform_name(item.get("semantic_name")) in supported_single_arm)
        if self.config.robot:
            self.registered_profile_ids.add(self.config.robot)
        self.defaults = self.config.load_defaults()
        aliases = (self.config.load_semantic_aliases() if self.config.semantic_aliases is not None
                   else getattr(getattr(self.assets, "metadata", None), "aliases", {}))
        self.config_summary = configuration_summary(self.config, self.assets, self.defaults)
        self.config_fingerprint = fingerprint(self.config_summary)
        if provider is None:
            if self.config.provider != "qwen" or not self.config.model:
                raise BrainError("config_missing", "configuration", "Configure a model or supply a replay provider")
            provider = QwenHTTPProvider(self.config.base_url, self.config.model,
                api_key=self.config.api_key.get_secret_value() if self.config.api_key else "",
                timeout=self.config.timeout, structured_output=self.config.structured_output,
                planner_max_completion_tokens=self.config.planner_max_completion_tokens,
                skill_planning_response_format=self.config.skill_planning_response_format,
                understanding_wire_format=self.config.understanding_wire_format,
                atomic_skill_prompt_path=self.config.control_skill_prompt_path())
        self.provider = provider
        if hasattr(provider, "set_asset_catalog") and getattr(provider, "live_catalog", True):
            # The adapter owns aliases for this exact OLS revision. Passing
            # ``None`` lets the public snapshot apply those aliases while
            # reserving every canonical name. A mug-only package may teach
            # Qwen that ``cup``/``杯子`` commonly refer to mug, but a later
            # package that publishes a real canonical ``cup`` keeps the two
            # assets distinct. The deterministic resolver retains its own
            # compatibility alias table.
            provider.set_asset_catalog(self.assets, aliases=None,
                                       registered_profiles=sorted(self.registered_profile_ids))
        if self.config.vision and (platform_factory is LocalScenePlatform or not hasattr(provider, "detect")):
            raise BrainError("vision_requires_rendering_platform", "configuration",
                             "Vision requires an explicit rendering platform and a detection provider; LocalScenePlatform has no images")
        category_aliases = getattr(getattr(self.assets, "metadata", None), "category_aliases", {})
        scene_reference_catalog = self.config.load_scene_reference_catalog()
        layout_interiors = SceneLayoutGeometryRegistry.from_path(self.config.scene_layout_interiors)
        editor = SceneEditor(self.assets, SceneLayoutPolicy(clearance_ratio=self.config.scene_layout_clearance_ratio,
                                                            grid_size=self.config.scene_layout_grid_size), seed=self.config.seed,
                             aliases=aliases, category_aliases=category_aliases,
                             default_scene_edit_assets=self.config.default_scene_edit_assets,
                             scale_policy=self.config.scale_policy(), scale_defaults=self.defaults,
                             table_metadata_ref=self.config.bootstrap_settings().get("default_table_metadata_ref"),
                             layout_interiors=layout_interiors,
                             scene_reference_catalog=scene_reference_catalog)
        self.pipeline = BrainPipeline(provider, self.assets, scene_editor=editor,
                                      vision_provider=provider if self.config.vision else None,
                                      skill_planning_provider=provider if hasattr(provider, "plan") else None,
                                      planner_mode=self.config.planner, robot=self.config.robot,
                                      query_near_distance_m=self.config.query_near_distance_m,
                                      aliases=self.config.load_semantic_aliases() if self.config.semantic_aliases else None,
                                      registered_profiles=sorted(self.registered_profile_ids),
                                      primary_table_metadata_ref=self.config.default_table_metadata_ref,
                                      workspace_center_m=((self.defaults.workspace_min[0] + self.defaults.workspace_max[0]) / 2,
                                                          (self.defaults.workspace_min[1] + self.defaults.workspace_max[1]) / 2),
                                      placement_policy_version="grid-v2",
                                      motion_policy_version="motion-v1",
                                      scene_reference_catalog=scene_reference_catalog,
                                      catalog_for_provider=getattr(provider, "live_catalog", True),
                                      layout_fonts=self.config.layout_fonts,
                                      control_skill_contract=contract_snapshot,
                                      cooperation_facts_path=config.cooperation_facts_path)
        bootstrap = self.config.bootstrap_settings()
        self.bootstrapper = SceneBootstrapper(self.assets, self.defaults, robot=self.config.robot, seed=self.config.seed,
            layout_policy=editor.layout,
            table_metadata_ref=bootstrap.get("default_table_metadata_ref"),
            robot_metadata_ref=bootstrap.get("default_robot_metadata_ref"),
            robot_driver=bootstrap.get("default_robot_driver"),
            aliases=aliases, category_aliases=category_aliases,
            default_scene_edit_assets=self.config.default_scene_edit_assets,
            scene_reference_catalog=scene_reference_catalog)
        self.codec = SceneFileCodec(self.assets)
        if self.config.default_scene:
            template = self.codec.load(self.config.default_scene)
            self.bootstrapper.template_scene = template
            from .scene.scene_graph import world_transform
            # The editor defaults contain bootstrap IDs, while an imported
            # browser scene may remap platform object IDs.  Resolve the table
            # from the template's metadata instead of assuming the numeric
            # bootstrap ID remains valid.
            try:
                table_id = editor._default_surface_id(template, self.defaults)
            except ValueError:
                table_id = self.defaults.table_object_id
            editor.scale_table_transform = world_transform(template, table_id)
        self.writer = ArtifactWriter(self.config.output_dir)
        self.sessions = {}
        self.store = SessionStore(self.config.output_dir)
        self.revisions = {}
        self.platform_factory = platform_factory

    @staticmethod
    def _validate_recovery_u_conditions(turn, evidence, *, aliases=None, reference_catalog=None):
        """Ensure ordinary U did not silently drop R's accepted fields."""
        amendments = (evidence or {}).get("accepted_amendments") or []
        if not amendments:
            return
        operations = []
        entities = []
        relations = []
        if getattr(turn, "task_intent", None) is not None:
            operations = list(turn.task_intent.operations)
            entities = list(turn.task_intent.entities)
            relations = list(turn.task_intent.spatial_relations)
        scene_edit = getattr(turn, "scene_edit", None)
        if scene_edit is not None:
            operations = list(scene_edit.operations)
            entities = list(scene_edit.entities)
            relations = list(scene_edit.relations)
        query = getattr(turn, "scene_query", None)
        layout = getattr(turn, "arrangement_spec", None)
        if query is not None:
            entities, relations = query.entities, query.relations
        elif layout is not None:
            entities, relations = layout.members, layout.selection_relations
        def text(value):
            return str(value).strip().lower() if value is not None else ""
        from .asset_name_normalization import canonical_name
        def subjects_for(role):
            # R describes the manipulated object as source. Scene edits use
            # target for that same role; do not apply this alias to robot goals.
            if query is not None:
                if role in {"source", "target"}:
                    return {query.target}
                if role == "reference":
                    return {query.reference} - {None}
            if layout is not None and role in {"source", "target", "member"}:
                return {e.entity_id for e in layout.members}
            attribute = "target" if scene_edit is not None and role == "source" else role
            if attribute in {"source", "destination", "target", "reference"}:
                return {text(getattr(op, attribute, None)) for op in operations} - {""}
            return {text(e.entity_id) for e in entities
                    if canonical_name(role, aliases) in {canonical_name(e.entity_id, aliases),
                                                        canonical_name(e.semantic_name, aliases)}}
        def entity_matches(entity, value):
            names = [entity.entity_id, entity.semantic_name, *getattr(entity, "aliases", []),
                     *getattr(entity, "tags", [])]
            return canonical_name(value, aliases) in {canonical_name(n, aliases) for n in names}
        for amendment in amendments:
            field, value = text(amendment.get("field")), amendment.get("value")
            wanted = text(value)
            found = False
            if field == "initial_robot_asset":
                found = text(getattr(turn, "initial_robot_asset", None)) == wanted
            elif field == "color":
                found = any(text(getattr(item, "color", None)) == wanted for item in entities)
                found = found or any(text((getattr(op, "properties", {}) or {}).get("color")) == wanted
                                     for op in operations)
            elif field == "quantity":
                # R's value is an Any wire field: JSON "2" and 2 denote the
                # same positive integral quantity, not an arbitrary phrase.
                count = value if type(value) is int else (
                    int(value) if isinstance(value, str) and value.isascii()
                    and value.isdigit() and len(value) < 10 else None)
                role = text(amendment.get("subject_role"))
                subjects = subjects_for(role)
                found = count is not None and count > 0 and any(
                    text(item.entity_id) in subjects and getattr(item, "count", None) == count
                    for item in entities)
            elif field == "distance":
                found = any(getattr(item, "distance_m", None) is not None
                            and abs(float(item.distance_m) - float(value)) <= 1e-9 for item in operations)
            elif field in {"target", "reference", "selection"}:
                role = text(amendment.get("subject_role"))
                subjects = subjects_for(role)
                if field == "selection":
                    from .semantics.recovery_selection import spatial_selection_matches
                    spatial = spatial_selection_matches(amendment, relations, subjects, entities,
                                                        aliases, reference_catalog)
                    if spatial is False:
                        raise ValueError("failure_context_u_condition_lost:selection")
                    if spatial is True:
                        continue
                found = wanted in subjects or any(text(e.entity_id) in subjects and entity_matches(e, value)
                                                  for e in entities)
                if field == "selection":
                    if wanted == "all":
                        found = found or any(text(e.entity_id) in subjects and (
                            text(getattr(e, "quantity_mode", None)) == "all"
                            or getattr(e, "all_available", False) is True) for e in entities)
                    id_match = re.fullmatch(r"(?:(?:object_?id|instance_?id|ID|对象编号)\s*[:=]?\s*)?([0-9]{1,9})", value.strip(), re.IGNORECASE) if isinstance(value, str) else None
                    explicit_id = value if type(value) is int else (int(id_match.group(1)) if id_match else None)
                    if explicit_id is not None:
                        # This verifies that U preserved an explicit ID. Normal
                        # grounding still verifies existence and admissibility.
                        found = found or any(text(e.entity_id) in subjects
                            and getattr(e, "scene_object_ids", []) == [explicit_id] for e in entities)
            elif field == "operation":
                found = any(text(getattr(op, "task_type", None)) == wanted
                            or text(getattr(op, "operation", None)) == wanted for op in operations)
            elif field == "placement":
                found = any(text(getattr(getattr(op, "placement_target", None), "kind", None)) == wanted
                            or text(getattr(getattr(op, "placement_target", None), "relation", None)) == wanted
                            or text(getattr(op, "relation", None)) == wanted
                            for op in operations)
            if not found:
                raise ValueError(f"failure_context_u_condition_lost:{field}")

    def refresh_assets(self) -> bool:
        """Reload a changed OLS catalog without rebuilding sessions.

        The adapter is read-only, so a refresh is safe to stage off to the
        side.  Asset-dependent pipeline helpers are rebound only after the
        replacement adapter has passed all metadata/AABB checks.  Existing
        Scene snapshots remain untouched; the new catalog is used by the next
        understanding turn and by subsequent geometry resolution.
        """
        adapter = self.assets
        if not hasattr(adapter, "refresh_from_source"):
            return False
        aliases = self.config.load_semantic_aliases() if self.config.semantic_aliases else {}
        # Alias metadata is part of the request-scoped catalog revision. Set
        # it before refreshing so an alias-file update is visible even when
        # the OLS files themselves did not change.
        if hasattr(adapter, "catalog_aliases"):
            adapter.catalog_aliases = dict(aliases)
        previous_catalog_revision = adapter.catalog_snapshot(
            aliases=None, registered_profiles=sorted(self.registered_profile_ids)
        ).revision
        changed = adapter.refresh_from_source()
        current_catalog_revision = adapter.catalog_snapshot(
            aliases=None, registered_profiles=sorted(self.registered_profile_ids)
        ).revision
        changed = changed or current_catalog_revision != previous_catalog_revision
        if not changed:
            return False
        self.robot_assembly = OlsRobotAssemblyAdapter(self.assets, self.config.robot_collision_profiles)
        self.config_summary = configuration_summary(self.config, self.assets, self.defaults)
        self.config_fingerprint = fingerprint(self.config_summary)
        self.pipeline.assets = self.assets
        self.pipeline.grounder.assets = self.assets
        self.pipeline.motion.assets = self.assets
        self.pipeline.scene_editor.assets = self.assets
        self.pipeline.aliases = aliases
        self.pipeline.category_aliases = getattr(getattr(self.assets, "metadata", None), "category_aliases", {})
        self.pipeline.grounder.aliases = aliases
        self.pipeline.grounder.category_aliases = self.pipeline.category_aliases
        self.pipeline.scene_editor.aliases = aliases
        self.pipeline.scene_editor.category_aliases = self.pipeline.category_aliases
        # Keep the live snapshot tied to this adapter's current OLS revision;
        # its collision-safe aliases are included by ``None``.
        self.pipeline.asset_catalog = self.assets.catalog_snapshot(
            aliases=None, registered_profiles=sorted(self.registered_profile_ids))
        self.bootstrapper.assets = self.assets
        self.bootstrapper.resolver.catalog = self.assets
        self.bootstrapper.resolver.aliases = dict(aliases)
        self.codec.assets = self.assets
        if hasattr(self.provider, "set_asset_catalog"):
            self.provider.set_asset_catalog(self.assets, aliases=None,
                                            registered_profiles=sorted(self.registered_profile_ids))
        return True

    def get_session(self, session_id):
        safe_identifier(session_id)
        state = self.store.load(session_id)
        from .session.publication_store import PublicationStore
        PublicationStore(self.store.directory(session_id)).require_checkpoint(state)
        if session_id not in self.sessions or state is not None and state.revision > self.revisions.get(session_id, 0):
            # Scene Semantic queries do not require mesh resources. Resolve
            # MetadataRef only when geometry is actually needed, not on restore.
            from .scene.component_reference_registry import ComponentReferenceRegistry
            session = BrainSession(None, self.pipeline, self.platform_factory(), robot_profiles=self.config.robot_profiles,
                reference_registry=ComponentReferenceRegistry(self.config.component_reference_rules),
                release_policy=self.config.release_policy)
            session.robot_assembly_adapter = self.robot_assembly
            session.scene_id_bits = self.config.scene_id_bits
            self.sessions[session_id] = self.store.restore(state, session) if state else session
            self.sessions[session_id].persist_identity_reservation = lambda: self._save_session(session_id)
            from .session.original_scene_store import OriginalSceneStore
            self.sessions[session_id].original_store = OriginalSceneStore(self.store.directory(session_id))
            # LocalScenePlatform edits metadata only. External platforms must
            # explicitly opt into destructive scene resets via configuration.
            self.sessions[session_id].scene_reset_allowed = self.platform_factory is LocalScenePlatform or self.config.allow_scene_reset
            self.sessions[session_id].restored_config_fingerprint = state.config_fingerprint if state else None
            self.revisions[session_id] = state.revision if state else 0
            if self.sessions[session_id].scene is not None and getattr(self.sessions[session_id], "robot_asset", None) is None:
                restored = self.sessions[session_id]
                binding = self.robot_assembly.scene_binding(restored.scene)
                restored.robot_asset = binding.get("robot_asset")
                restored.gripper_asset = binding.get("gripper_asset")
                restored.camera_asset = binding.get("camera_asset")
                restored.execution_capability = restored._platform_execution_capability()
        return self.sessions[session_id]

    def load_scene(self, session_id, path):
        with self.store.lock(session_id):
            scene = self._load_scene(session_id, path)
            self._save_session(session_id)
            return scene

    def _load_scene(self, session_id, path):
        session = self.get_session(session_id)
        # v0.2 distinguishes the one-time scene import from a platform
        # rebind.  Replacing an already initialized session through the
        # generic load path would silently reset its platform/original/plan
        # bindings, so callers must create a new session for another initial
        # import.  The browser's protocol-empty placeholder is still treated
        # as uninitialized and may be replaced on the first import.
        # Preserve the stronger pending-execution guard for recovery callers;
        # a replacement import must never mask an unresolved dispatch.
        if session.pending_execution_request is not None:
            raise ValueError("execution_pending")
        if session.scene is not None and not self._is_uninitialized_empty_scene(session):
            raise ValueError("capability_unsupported: scene import is only allowed before session initialization; use a new session for another platform")
        scene = self.codec.load(path)
        return self._load_scene_object(session_id, scene)

    def refresh_control_contract(self):
        """Refresh only an operator-configured snapshot, never an LLM claim."""
        path = self.config.control_skill_contract_path
        if not path:
            return
        from .contracts.control_skill_contract import ControlSkillContract
        incoming = ControlSkillContract.model_validate_json(Path(path).read_text(encoding="utf-8"))
        previous = self.pipeline.control_skill_contract
        previous = ControlSkillContract.model_validate(previous) if previous is not None else None
        if previous == incoming:
            return
        if previous is not None and previous.revision == incoming.revision:
            raise ValueError("control_skill_contract_revision_reused")
        if any(session.pending_execution_request is not None for session in self.sessions.values()):
            raise ValueError("control_skill_contract_changed_during_execution")
        for session in self.sessions.values():
            session._invalidate_plans()
        self.pipeline.control_skill_contract = incoming

    def _resolve_imported_profile(self, scene):
        declared = scene.raw_document().get("robot_setup")
        if declared is not None and self.config.scene_robot_profile is not None:
            from .contracts.robot_setup import RobotSetup
            setup = RobotSetup.model_validate(declared)
            configured = self.config.robot_profiles.profiles[self.config.scene_robot_profile]
            if (setup.mode, setup.profile_id) != (configured.setup.mode, configured.setup.profile_id):
                raise ValueError("robot_profile_scene_mode_mismatch")
        resolved = self.config.robot_profiles.resolve_scene(scene)
        if self.config.scene_robot_profile is not None:
            configured = self.config.robot_profiles.profiles[self.config.scene_robot_profile]
            if resolved is not None:
                if (resolved.setup.mode, resolved.setup.profile_id) != (configured.setup.mode, configured.setup.profile_id):
                    raise ValueError("robot_profile_scene_mode_mismatch")
                return resolved
            if declared is not None:
                raise ValueError("robot_profile_scene_mode_mismatch")
            configured.validate_scene(scene)
            return configured
        return resolved

    def _load_scene_object(self, session_id, scene):
        """Validate and commit one initial import after semantic policy checks."""
        session = self.get_session(session_id)
        if session.pending_execution_request is not None:
            raise ValueError("execution_pending")
        if session.scene is not None and not self._is_uninitialized_empty_scene(session):
            raise ValueError("capability_unsupported: scene import is only allowed before session initialization; use a new session for another platform")
        # Normalize the imported platform before it becomes the session
        # baseline.  In particular this carries a robot-specific
        # RobotModelRef/collision profile to the control bridge.
        scene, _ = self.robot_assembly.ensure_scene_robot_config(scene)
        profile = self._resolve_imported_profile(scene)
        if profile is None and self.config.scene_platform_object_ids is not None:
            if not self.config.scene_platform_object_ids <= {o.object_id_in_scene for o in scene.objects}:
                raise ValueError("scene_platform_manifest_invalid")
        session.initialize_scene(scene)
        binding = self.robot_assembly.scene_binding(scene)
        session.robot_asset, session.gripper_asset, session.camera_asset = binding.get("robot_asset"), binding.get("gripper_asset"), binding.get("camera_asset")
        # A profile that just validated its manifest is the deployment's own
        # opt-in, so it outranks the scene gate; that gate only judges platforms
        # with no declared manifest (and refuses multi-arm scenes outright).
        session.execution_capability = (("supported" if profile.setup.mode == "single" else "unsupported")
                                        if profile is not None else session._platform_execution_capability())
        if profile is not None:
            session.bind_imported_profile(profile)
        elif self.config.scene_platform_object_ids is not None:
            session.platform_object_ids = set(self.config.scene_platform_object_ids)
        # The acknowledged import, not its first edited successor, is original.
        # Persist first so a later understanding/publication failure cannot lose
        # the platform-confirmed import; capture_once keeps earlier originals.
        self._save_session(session_id)
        # An explicitly imported empty template is still a valid original
        # snapshot.  Do not wait for the first added object: otherwise the
        # first edit becomes part of ``original_scene.json`` and later
        # "原始场景" edits cannot reproduce the imported scene.
        self._capture_original(session_id, request_id="import-" + uuid.uuid4().hex,
                               source="uploaded", allow_empty=True)
        return scene

    def _capture_original(self, session_id, *, request_id, source, allow_empty=False):
        from .session.original_scene_store import OriginalSceneStore
        session = self.sessions[session_id]
        if session.scene is not None and session.original_scene_manifest is None:
            session.original_scene_manifest = OriginalSceneStore(self.store.directory(session_id)).capture_once(
                session.scene, platform_object_ids=session.platform_object_ids, request_id=request_id,
                source=source, robot_setup=session.robot_setup, config_fingerprint=self.config_fingerprint,
                arrangement_records=[record for record in session.arrangement_index.snapshot()
                                     if record["scene_id"] == session.scene.scene_id],
                profile_object_map=session.profile_object_map, allow_empty=allow_empty)

    def accept_browser_scene(self, session_id, scene, *, platform_object_ids=None,
                             change_kind="scene_edit"):
        """External editor metadata sync, distinct from execution reconciliation."""
        with self.store.lock(session_id):
            session = self.get_session(session_id)
            candidate = self.codec.decode(scene.raw_document() if hasattr(scene, "raw_document")
                                          else (scene.model_dump(mode="json") if hasattr(scene, "model_dump") else scene))
            # Keep the browser document byte-for-byte authoritative here.  The
            # collision profile is an execution-only adapter concern; injecting
            # an opaque RobotModelRef into the candidate before ``platform.adopt``
            # changes its digest and makes a scene that exactly matches Gateway
            # look like a browser/Gateway conflict.  Execution gets the enriched
            # copy in WebService.execute, after the live scene has been adopted.
            manifest = platform_object_ids if platform_object_ids is not None else self.config.scene_platform_object_ids
            if manifest is None:
                raise ValueError("browser_platform_manifest_required")
            initial_import = session.scene is None
            profile = self._resolve_imported_profile(candidate) if initial_import else None
            changed = session.accept_browser_scene(candidate, platform_object_ids=manifest,
                                                   change_kind=change_kind)
            if initial_import:
                if profile is not None:
                    session.bind_imported_profile(profile)
                classified = self.robot_assembly.classify_scene(candidate)
                if classified["arm"]:
                    binding = self.robot_assembly.scene_binding(candidate)
                    session.robot_asset = binding.get("robot_asset")
                    session.gripper_asset = binding.get("gripper_asset")
                    session.camera_asset = binding.get("camera_asset")
                session.execution_capability = session._platform_execution_capability(candidate)
            self._save_session(session_id)
            self._capture_original(session_id, request_id="browser-import-" + uuid.uuid4().hex, source="uploaded", allow_empty=True)
            self._save_session(session_id)
            return changed

    def _editor_defaults(self, session):
        """Allow implicit additions only on the explicitly configured editor table.

        This does not apply the default workspace to arbitrary imported scenes.
        """
        if self.bootstrapper.template_scene is None or session.scene is None:
            return None
        # Automatically bootstrapped sessions already carry a Brain-owned
        # template and platform manifest.  Keep the same table/workspace
        # defaults available after an original-scene derivation, whose new
        # scene id and task objects no longer compare equal to the template.
        # Uploaded scenes remain excluded unless their configured manifest
        # explicitly opts them in.
        manifest = session.original_scene_manifest
        if manifest is not None and manifest.source == "generated":
            return self.defaults
        # An explicitly imported editor scene is also eligible when its
        # configured platform manifest identifies the scene.  After deriving
        # an original-scene edit the scene id changes, so comparing the whole
        # scene to the template would incorrectly drop the editor defaults on
        # the second original-scene operation.
        if manifest is not None and manifest.source == "uploaded":
            scene_name = getattr(session.scene, "scene_name", None)
            configured = self.config.editor_scene_manifests.get(scene_name, [])
            imported_platform = set(manifest.platform_object_ids)
            if configured and set(configured) == imported_platform:
                return self.defaults
        if not self.config.editor_scene_manifests:
            return None
        from .scene.component_access import SceneIndex
        from .scene.scene_graph import world_transform
        identifier = self.defaults.table_object_id
        try:
            actual, template = SceneIndex(session.scene), SceneIndex(self.bootstrapper.template_scene)
            if (identifier in (session.platform_object_ids or set())
                    and actual.metadata_ref_properties(identifier) == template.metadata_ref_properties(identifier)
                    and world_transform(session.scene, identifier) == world_transform(self.bootstrapper.template_scene, identifier)):
                return self.defaults
        except (LookupError, ValueError):
            pass
        return None

    def handle(self, instruction, *, session_id=None, scene_path=None, origin="external", expected_turn_kind=None,
               prepared_turn=None, response_language=None):
        from .response_language import responding_in
        if prepared_turn is not None and origin != "internal_step":
            raise ValueError("prepared_turn_internal_only")
        session_id = session_id or uuid.uuid4().hex
        report = None
        try:
            with self.store.lock(session_id):
                session = self.get_session(session_id)
                if response_language:
                    if response_language not in {"zh-CN","en-US"}:
                        raise ValueError("response_language_invalid")
                    session.response_language = response_language
                locale = response_language or (session.response_language if origin == "external" else None)
                with responding_in(locale):
                    report = self._handle(instruction, session_id=session_id, scene_path=scene_path,
                                      expected_turn_kind=expected_turn_kind, prepared_turn=prepared_turn)
                if origin == "external":
                    self._record_cli_turn(session_id, instruction, report)
                return report
        except Exception as exc:
            if report is not None:
                # Conversation persistence happens after _handle may already
                # have committed/published. Never replace that evidence with a
                # fresh request reporting an unchanged scene.
                secret = self.config.api_key.get_secret_value() if self.config.api_key else None
                issue = self._issue(exc, "conversation_persistence")
                issue = BrainIssue.model_validate(redact(issue.model_dump(), secret))
                report.run_status = "failed"
                report.metrics["conversation_persistence_error"] = issue.model_dump(mode="json")
                if report.error is None:
                    report.error = issue
                    report.reply = "对话记录保存失败；场景提交状态：" + report.scene_commit_status
                report.assumptions.append("Conversation persistence failed; inspect the original request before retrying commands")
                return report
            # Lock/restore failures happen before a safe request directory can
            # be published. Still return a complete report, never old artifacts.
            issue = self._issue(exc, "session_restore")
            secret = self.config.api_key.get_secret_value() if self.config.api_key else None
            issue = BrainIssue.model_validate(redact(issue.model_dump(), secret))
            return BrainRunReport(session_id=session_id, request_id=uuid.uuid4().hex,
                run_status="blocked" if issue.code == "session_busy" else "failed",
                provider=self.config.provider, error=issue, reply=issue.message,
                metrics={"understanding_calls":0, "vision_calls":0, "skill_planning_calls":0,
                         "planner_requested":self.config.planner, "planner_used":None, "model_calls":[]})

    def _record_cli_turn(self, session_id, instruction, report):
        """Record direct/CLI outer turns; WebService uses its richer finalizer."""
        from .session.conversation_memory import ConversationTurn, EffectEvidence, SemanticDraft, SelectionDecision
        from .session.conversation_journal import ConversationJournal
        session = self.get_session(session_id)
        outcome = "clarification_required" if report.turn_status == "clarification_required" else (
            "failed" if report.run_status != "success" else
            "scene_updated" if report.delivery_status == "scene_updated" else
            "plan_ready" if report.delivery_status == "commands_exported" else
            "robot_configured" if report.delivery_status == "robot_configured" else
            "answered" if report.delivery_status in {"answered", "session_controlled"} else "failed")
        error_code = report.error.code if report.error else None
        turn = ConversationTurn(
            turn_id=report.request_id, session_id=session_id,
            sequence=len(session.conversation_memory.recent_turns) + len(session.conversation_memory.archived_turn_ids) + 1,
            raw_user_text=instruction, effective_instruction=instruction,
            assistant_final_text=report.reply, final_outcome=outcome,
            final_error_code=error_code, web_task_id=None,
            scene_commit_status=report.scene_commit_status,
            execution_status="executed" if report.executed else "not_executed",
            executed=report.executed,
            effect_evidence=EffectEvidence(
                scene_effect="committed" if report.scene_commit_status == "committed" else "none_confirmed",
                execution_effect="completed" if report.executed else "not_started",
                evidence_source=["application_report"]),
            auto_selection_decisions=[SelectionDecision.model_validate(item) for item in
                                      report.metrics.get("selection_decisions", [])],
        )
        failed = outcome in {"failed", "clarification_required"}
        if failed:
            session.conversation_memory.begin_failure(
                turn, question=report.clarification_question,
                draft=SemanticDraft(source_request_id=report.request_id,
                    validity="partial_semantics" if outcome == "clarification_required" else "unparsed",
                    unresolved_slots=[report.clarification_question] if report.clarification_question else []))
            if session.conversation_memory.active_failure_chain is not None:
                session.conversation_memory.active_failure_chain.selection_decisions = list(turn.auto_selection_decisions)
        else:
            chain = session.conversation_memory.active_failure_chain
            if chain is not None and chain.state.value not in {"exhausted", "blocked_reconciliation"}:
                chain.state = type(chain.state).RESOLVED
            session.conversation_memory.upsert_turn(turn)
        self._save_session(session_id)
        chain = session.conversation_memory.active_failure_chain
        info = {"turn_id": turn.turn_id,
                "root_failure_turn_id": chain.root_failure_turn_id if chain else None,
                "chain_state": chain.state.value if chain else None,
                "failed_user_turns": chain.failed_user_turn_count if chain else 0,
                "max_failed_user_turns": self.config.conversation_recovery_max_failed_user_turns,
                "continuation_available": bool(chain and chain.state.value == "waiting_user"),
                "prefer_auto_resolve": bool(getattr(session, "prefer_auto_resolve", False))}
        report.conversation = info
        ConversationJournal(self.store.directory(session_id)).write(
            turn.turn_id, {"turn": turn.model_dump(mode="json"), "conversation": info})

    def get_publication_status(self, session_id, request_id):
        """Read commit facts even when checkpoint restoration is blocked."""
        from .session.publication_store import PublicationStore
        with self.store.lock(session_id):
            return PublicationStore(self.store.directory(session_id)).read(request_id)

    def _save_session(self, session_id):
        self.revisions[session_id] = self.store.save(session_id, self.sessions[session_id],
            revision=self.revisions.get(session_id, 0) + 1, config_fingerprint=self.config_fingerprint)

    @staticmethod
    def _scene_digest(scene):
        if scene is None:
            return None
        from .web.protocol import digest
        return digest(scene)

    @staticmethod
    def _platform_signature(session):
        """Stable evidence for the platform portion of a published plan."""
        from .scene.component_access import SceneIndex
        import hashlib
        import json
        scene = session.scene
        if scene is None:
            return None
        ids = sorted(session.platform_object_ids or ())
        index = SceneIndex(scene)
        payload = []
        for identifier in ids:
            try:
                value = index.object(identifier).model_dump(mode="json")
            except LookupError:
                continue
            for component in value.get("components", []):
                if component.get("component_type") == "RobotDriver":
                    component.get("properties", {}).pop("now_joint_positions_rad", None)
            payload.append(value)
        return hashlib.sha256(json.dumps({
            "robot_asset": session.robot_asset,
            "gripper_asset": session.gripper_asset,
            "camera_asset": session.camera_asset,
            "robot_setup_revision": session.robot_setup_revision,
            "objects": payload,
        }, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def _is_uninitialized_empty_scene(session):
        """Return whether the browser's empty document is only a bootstrap placeholder.

        WebEditor creates a session from ``scene_id=0`` with no objects before the
        first command.  That document is not an initialized Brain scene: treating
        it as a normal scene skips the configured table/robot bootstrap and makes
        multi-object ``on table`` edits fail during layout.  Once a session has an
        original snapshot, platform manifest, or non-empty scene, the empty
        document is no longer allowed to reset it and normal CAS validation stays
        in force.
        """
        scene = session.scene
        return (scene is not None and scene.scene_id == 0 and not scene.objects
                and session.original_scene_manifest is None
                and not (session.platform_object_ids or set())
                and session.sync_state == "synchronized"
                and session.session_phase == "setup")

    def mark_dispatched(self, session_id, commands):
        with self.store.lock(session_id):
            session = self.get_session(session_id)
            from .contracts.commands import canonical_commands
            path = Path(self.config.output_dir).resolve() / safe_identifier(session_id) / safe_identifier(commands.request_id) / "commands.json"
            if not path.is_file() or json.loads(path.read_text(encoding="utf-8")) != canonical_commands(commands):
                raise ValueError("execution_export_artifact_missing_or_changed")
            session.mark_dispatched(commands)
            self._save_session(session_id)

    def apply_execution_feedback(self, session_id, feedback, *, confirmed_scene=None, feedback_source="external"):
        with self.store.lock(session_id):
            session = self.get_session(session_id)
            try:
                return session.apply_execution_feedback(feedback, confirmed_scene=confirmed_scene,
                                                        feedback_source=feedback_source)
            finally:
                self._save_session(session_id)

    def reconcile_scene_and_robot_state(self, session_id, *, confirmed_scene, confirmed_arms,
                                        source_request_id, robot_setup_revision, source="external"):
        with self.store.lock(session_id):
            session = self.get_session(session_id)
            try:
                return session.reconcile_scene_and_robot_state(confirmed_scene=confirmed_scene,
                    confirmed_arms=confirmed_arms, source_request_id=source_request_id,
                    robot_setup_revision=robot_setup_revision, source=source)
            finally:
                self._save_session(session_id)

    def confirm_robot_state(self, session_id, state, *, scene_id, scene_version, robot_setup_revision, source="external"):
        with self.store.lock(session_id):
            session = self.get_session(session_id)
            session.confirm_robot_state(state, scene_id=scene_id, scene_version=scene_version,
                                        robot_setup_revision=robot_setup_revision, source=source)
            self._save_session(session_id)

    def _handle(self, instruction, *, session_id, scene_path=None, expected_turn_kind=None, prepared_turn=None):
        request_id = uuid.uuid4().hex
        session = self.get_session(session_id)
        started = time.monotonic()
        report = BrainRunReport(session_id=session_id, request_id=request_id, run_status="failed",
                                provider=self.config.provider)
        result = None
        turn = None
        debug = {}
        stage = "session"
        before = session.scene
        # A newly created WebEditor session may already contain its protocol
        # empty document.  Keep it as an uninitialized placeholder so the first
        # scene edit/robot task uses the same Brain-owned bootstrap path as a
        # session whose scene is literally ``None``.
        if self._is_uninitialized_empty_scene(session):
            session.scene_manager = None
            before = None
        calls_start = len(getattr(self.provider, "calls", []))
        # Replay and test providers keep the evidence they were given; only the
        # live provider holds a process-wide raw response that must not outlive
        # the turn that produced it.
        if hasattr(self.provider, "begin_turn"):
            self.provider.begin_turn(request_id)
        understanding_calls = 0
        self.pipeline.skill_planner.last_trace = None
        pending_import = None
        try:
            self.refresh_control_contract()
            contract = self.pipeline.control_skill_contract
            revision = (contract.get("revision") if isinstance(contract, dict) else getattr(contract, "revision", None))
            if any(command.get("schema_version") == "4.1" and command.get("skill_contract_revision") != revision
                   for command in session.exported_commands.values()):
                session._invalidate_plans()
            if session.session_action == "close":
                raise ValueError("session_closed")
            if scene_path is not None:
                stage = "scene_import"
                if session.scene is not None:
                    raise ValueError("scene_already_loaded: use explicit load_scene to replace it")
                # Parse and validate the document only after the session
                # identity check.  The external write/original snapshot is
                # deferred until the turn has passed the v0.2 policy gate;
                # a rejected platform-change request therefore has no import
                # side effect.
                pending_import = self.codec.load(scene_path)
                report.scene_source = "uploaded"
            elif session.scene is not None:
                report.scene_source = "session"
            stage = "understanding"
            understanding_calls = 0 if prepared_turn is not None else 1
            try:
                if prepared_turn is None:
                    turn = self.pipeline.understand_turn(instruction, scene=pending_import or session.scene,
                        dialogue=session.dialogue, arrangement_index=session.arrangement_index,
                        step_kind=expected_turn_kind, original_context=session.original_understanding_context(), mode_context=session.mode_context())
                else:
                    from .contracts.turn import BrainTurn
                    turn = BrainTurn.model_validate(prepared_turn.model_dump(mode="json"))
                    if turn.instruction != instruction:
                        raise ValueError("prepared_turn_instruction_mismatch")
                    from .pipeline import _action_route_hint, _check_action_route
                    turn = _check_action_route(turn, instruction, _action_route_hint(instruction))
            except Exception:
                # The uploaded document is an explicit initial import.  If
                # understanding is unavailable there is no accepted platform
                # rebind payload to reject, so preserve the historical import
                # semantics while still keeping the actual write deferred for
                # accepted turns that can be checked by ReleasePolicy.
                if pending_import is not None:
                    self._load_scene_object(session_id, pending_import)
                    report.scene_commit_status = "committed"
                raise
            if turn.status == "accepted" and expected_turn_kind and turn.turn_kind != expected_turn_kind:
                raise ValueError(f"segment_route_mismatch: 预期 {expected_turn_kind}，得到 {turn.turn_kind}，本步未执行")
            report.turn_kind, report.turn_status = turn.turn_kind, turn.status
            if turn.status != "accepted":
                if pending_import is not None:
                    self._load_scene_object(session_id, pending_import)
                    report.scene_commit_status = "committed"
                report.run_status = "blocked"
                report.clarification_question = turn.clarification_question
                report.reply = (turn.clarification_question or "需要澄清任务。") \
                    if turn.status == "clarification_required" else (turn.clarification_question or "不支持该任务。")
            else:
                # A locked single-arm session can report the mode mismatch
                # even when its deployment has no dual-arm capability contract.
                single_mode = ((session.robot_setup is not None and session.robot_setup.mode == "single")
                               or (session.robot_mode_lock is not None and session.robot_mode_lock.locked
                                   and session.robot_mode_lock.mode == "single"))
                if single_mode and turn.task_intent is not None:
                    turn.task_intent.require_single_arm_compatible()
                if (turn.turn_kind == "robot_task" and turn.task_intent is not None and not single_mode
                        and not (session.robot_setup is None and dual_bindings(pending_import or session.scene))
                        and (turn.task_intent.requires_dual or any(op.arm in {"left", "right"}
                                                                  for op in turn.task_intent.operations))):
                    contract = self.pipeline.control_skill_contract
                    if contract is None:
                        graphs = self.pipeline.task_graphs
                        drafts = []
                        for op in turn.task_intent.operations:
                            name = op.task_type.dual_recipe
                            if name in graphs.graphs:
                                drafts.append({"operation_id": op.operation_id, "graph": name,
                                    "revision": graphs.revision, "source": op.source or op.target,
                                    "destination": op.destination, "state": "unbound",
                                    "steps": [step.model_dump() for step in graphs.graphs[name].steps]})
                        raise BrainError("control_dual_arm_not_ready", "planning",
                            "Brain 已识别双臂任务。当前服务缺少 4.1 原子技能接口配置，尚未生成可下发命令。",
                            category="capability_unsupported", task_graph_drafts=drafts)
                    from .planning.dual_v4_planner import require_v4_contract
                    require_v4_contract(contract)
                if session.last_recovery_evidence is not None:
                    self._validate_recovery_u_conditions(turn, session.last_recovery_evidence,
                        aliases=self.pipeline.grounder.aliases,
                        reference_catalog=self.pipeline.grounder.scene_reference_catalog)
                session.check_turn(turn)
                if pending_import is not None:
                    self._load_scene_object(session_id, pending_import)
                    report.scene_commit_status = "committed"
                    # All subsequent processing is against the acknowledged
                    # imported scene, not the temporary read-only candidate.
                    session = self.get_session(session_id)
                bindings = None
                initial_robot = None
                initial_edit = None
                initial_layout = None
                initial_profile = None
                active_bootstrapper = self.bootstrapper
                if turn.initial_robot_asset is not None:
                    if self.robot_assembly is None:
                        raise ValueError("robot_assembly_adapter_unavailable")
                    requested = self.robot_assembly.resolve(turn.initial_robot_asset, role="arm")
                    if session.scene is not None:
                        current = self.robot_assembly.scene_binding(session.scene)
                        actual = self.robot_assembly.resolve(current["robot_asset"], role="arm")
                        if requested.asset_key != actual.asset_key:
                            raise ValueError("robot_initialization_requires_empty_session: 请新建空会话选择其他机械臂")
                    else:
                        import copy
                        from .scene.component_access import SceneIndex
                        if self.bootstrapper.template_scene is None:
                            raise ValueError("bootstrap_config_missing")
                        template, binding = self.robot_assembly.rebind_scene(
                            self.bootstrapper.template_scene, robot_asset=requested.semantic_name)
                        active_bootstrapper = copy.copy(self.bootstrapper)
                        active_bootstrapper.template_scene = template
                        arm_id = self.robot_assembly.classify_scene(template)["arm"][0][0]
                        active_bootstrapper.robot_ref = SceneIndex(template).metadata_ref(arm_id)
                        active_bootstrapper.driver = SceneIndex(template).robot_driver(arm_id)
                        active_bootstrapper.robot = requested.semantic_name
                if session.scene is None and turn.turn_kind not in {"scene_query", "session_control"}:
                    stage = "bootstrap"
                    from secrets import randbits
                    from .contracts.robot_setup import RobotSetupRequest
                    if turn.robot_asset_switch is not None:
                        if active_bootstrapper.template_scene is None:
                            raise ValueError("robot_asset_switch_requires_scene")
                        # Construct the requested assembly in memory first.
                        # The old path published the default template and then
                        # performed a second platform write for the switch,
                        # leaving a wrong first manifest/original on failures.
                        template = active_bootstrapper.template_scene.model_copy(
                            update={"scene_id": randbits(self.config.scene_id_bits), "scene_version": 1, "scene_sub_version": 0})
                        candidate, binding = self.robot_assembly.rebind_scene(
                            template, robot_asset=turn.robot_asset_switch.robot_asset,
                            gripper_asset=turn.robot_asset_switch.gripper_asset,
                            camera_asset=turn.robot_asset_switch.camera_asset,
                            next_object_id=max((o.object_id_in_scene for o in template.objects), default=-1) + 1)
                        candidate_payload = candidate.raw_document()
                        candidate_payload["scene_sub_version"] = 0
                        candidate = type(template).model_validate(candidate_payload)
                        session.initialize_scene(candidate)
                        session.robot_assembly_adapter = self.robot_assembly
                        session.robot_asset = binding.get("robot_asset")
                        session.gripper_asset = binding.get("gripper_asset")
                        session.camera_asset = binding.get("camera_asset")
                        session.platform_object_ids = self.robot_assembly.platform_object_ids(candidate)
                        session.execution_capability = session._platform_execution_capability(candidate)
                        report.scene_created = True
                        report.scene_commit_status = "committed"
                        report.scene_source = "generated"
                        report.platform_rebind_revision = session.platform_rebind_revision
                        initial = None
                    else:
                        setup_request = turn.robot_setup_request
                        if setup_request is None and turn.initial_robot_asset is None:
                            if turn.task_intent is not None and turn.task_intent.requires_dual:
                                setup_request = RobotSetupRequest(mode="dual")
                            elif self.config.robot_profiles.default_single is not None:
                                setup_request = RobotSetupRequest(mode="single")
                        if setup_request is not None:
                            initial_profile = self.config.robot_profiles.resolve(setup_request)
                            active_bootstrapper = self.bootstrapper.for_profile(initial_profile)
                        if turn.turn_kind == "scene_layout":
                            # A layout turn needs a real tabletop/workspace,
                            # but it must not be interpreted as a robot task.
                            # Start from the configured platform template and
                            # let the layout transaction add the requested
                            # instances in the processing phase.
                            if active_bootstrapper.template_scene is None:
                                raise ValueError("bootstrap_config_missing: scene_layout requires a configured workspace template")
                            # File-backed scenes retain a lossless raw document.
                            # model_copy updates only the typed identity, leaving
                            # SceneManager to reload the old template identity.
                            # Reparse the updated document so both views agree.
                            from .contracts.scene import parse_scene_document
                            template_document = active_bootstrapper.template_scene.raw_document()
                            template_document.update(scene_id=randbits(self.config.scene_id_bits),
                                                     scene_version=1, scene_sub_version=0)
                            initial_layout = parse_scene_document(template_document, uint32=False).view
                            initial = None
                        elif turn.turn_kind == "robot_config":
                            if initial_profile is None:
                                raise ValueError("robot_setup_profile_not_registered")
                            template = active_bootstrapper.template_scene.model_copy(update={"scene_id": randbits(self.config.scene_id_bits), "scene_version": 1})
                            session.initialize_scene(template)
                            session.bind_imported_profile(initial_profile)
                            report.scene_created = True
                            report.scene_commit_status = "committed"
                            initial = None
                        else:
                            initial = active_bootstrapper.prepare(turn, scene_id=randbits(self.config.scene_id_bits))
                        report.scene_source = "generated"
                        report.assumptions = initial.assumptions if initial is not None else []
                        if turn.turn_kind == "robot_task":
                            initial_robot = initial
                        elif turn.turn_kind == "scene_edit" and initial is not None:
                            initial_edit = initial
                        elif initial is not None:
                            session.initialize_scene(initial.scene)
                            report.scene_created = True
                            report.scene_commit_status = "committed"
                            bindings = initial.bindings_for(session.scene)
                            if initial_profile is not None:
                                session.bind_imported_profile(initial_profile)
                stage = "processing"
                if initial_layout is not None:
                    result = session.process_initial_edit_turn(request_id, turn, initial_layout,
                        bindings_override={}, edit_defaults=active_bootstrapper.defaults,
                        profile=initial_profile)
                    report.scene_created = True
                    report.scene_commit_status = "committed"
                elif initial_edit is not None:
                    result = session.process_initial_edit_turn(request_id, turn, initial_edit.scene,
                        bindings_override=initial_edit.bindings_for(initial_edit.scene),
                        edit_defaults=active_bootstrapper.defaults, profile=initial_profile)
                    report.scene_created = True
                    report.scene_commit_status = "committed"
                elif initial_robot is not None:
                    result = session.process_initial_robot_turn(request_id, turn, initial_robot.scene,
                        bindings_override=initial_robot.bindings_for(initial_robot.scene), profile=initial_profile)
                    report.scene_created = True
                    report.scene_commit_status = "committed"
                else:
                    result = session.process_turn(request_id, turn, bindings_override=bindings,
                                                  edit_defaults=self.defaults if report.scene_created else self._editor_defaults(session))
                if getattr(result, "assumptions", None):
                    report.assumptions.extend(result.assumptions)
                report.run_status = "success"
                if result.robot_setup_was_changed:
                    report.scene_commit_status = "committed"
                if result.platform_rebind is not None:
                    report.scene_commit_status = ("committed" if report.scene_created
                                                  else ("unchanged" if result.platform_rebind.get("noop") else "committed"))
                    report.execution_capability = session.execution_capability
                    report.robot_asset = session.robot_asset
                    report.gripper_asset = session.gripper_asset
                    report.camera_asset = session.camera_asset
                    report.platform_rebind_revision = session.platform_rebind_revision
                if report.scene_created and result.platform_rebind is None:
                    if turn.initial_robot_asset is not None:
                        binding = self.robot_assembly.scene_binding(session.scene)
                        session.robot_asset = binding.get("robot_asset")
                        session.gripper_asset = binding.get("gripper_asset")
                        session.camera_asset = binding.get("camera_asset")
                    session.platform_object_ids = ({o.object_id_in_scene for o in active_bootstrapper.template_scene.objects}
                        if active_bootstrapper.template_scene is not None else {self.defaults.table_object_id, self.defaults.robot_object_id})
                if result.commands is not None:
                    report.delivery_status = "commands_exported"
                    report.reply = "已生成任务计划，尚未执行。"
                elif result.robot_setup_changed is not None:
                    report.delivery_status = "robot_configured"
                    report.reply = ("机器人配置已更新（未执行机器人动作）。" if result.robot_setup_was_changed or report.scene_created
                                    else "已是该机器人配置，场景未改变。")
                elif result.platform_rebind is not None:
                    report.delivery_status = "robot_configured"
                    if result.platform_rebind.get("noop") and not report.scene_created:
                        report.reply = "已是该机器人及配件装配，场景未改变。"
                    elif report.execution_capability == "unsupported":
                        report.reply = "场景平台已切换，但该机器人平台暂不支持 Brain 规划或执行。"
                    else:
                        report.reply = "机器人及配件装配已切换（未执行机器人动作）。"
                elif result.scene_patch is not None or result.scene_replacement is not None:
                    report.delivery_status = "scene_updated"
                    report.scene_commit_status = "committed"
                    report.reply = ("场景布局已提交（未运行仿真）。"
                                    if result.layout_plan is not None else "场景元数据已更新（未运行仿真）。")
                    default_choices = [item for item in report.assumptions
                                       if item.startswith("source=default_asset:")]
                    alternatives = [item for item in report.assumptions
                                    if item.startswith("alternatives=")]
                    if default_choices:
                        report.reply += " 已按默认样式放置；如需其他款式，请说明颜色或款式。"
                        if alternatives:
                            report.reply += " 当前还有候选：" + alternatives[0].split("=", 1)[1] + "。"
                elif result.scene_query_result is not None:
                    query = result.scene_query_result
                    report.delivery_status = "answered"
                    if query.reply:
                        report.reply = query.reply
                    elif query.query_type == "count":
                        report.reply = f"匹配对象共 {query.count} 个。"
                    elif query.query_type == "existence":
                        report.reply = "存在匹配对象。" if query.exists else "不存在匹配对象。"
                    else:
                        report.reply = str(query.positions if query.query_type == "position" else query.states)
                else:
                    report.delivery_status = "session_controlled"
                    report.reply = "会话状态：" + result.session_action.action
        except Exception as exc:
            if self.config.debug:
                debug["traceback"] = traceback.format_exc()
            report.error = self._issue(exc, stage)
            # A genuinely uploaded empty scene has no Brain-owned default
            # workspace.  Keep the low-level editor distinction for direct
            # callers, but expose the actionable Web/CLI contract to users:
            # this is missing default surface data, not an unresolved object
            # name that can be fixed by guessing a table.
            if (report.error.code == "scene_edit_reference_missing"
                    and session.scene is not None and not session.scene.objects):
                report.error = report.error.model_copy(update={
                    "code": "scene_edit_default_surface_missing",
                    "message": "scene_edit_default_surface_missing",
                })
            from .scene.user_feedback import explain_issue
            explain_issue(report.error, exc, session.scene, self.assets)
            report.run_status = "blocked" if report.error.code.startswith(("scene_required", "grounding_", "bootstrap_", "asset_", "holding_", "plan_", "capability_", "dialogue_", "motion_", "execution_pending", "session_paused", "scene_sync_", "scene_reference_", "scene_edit_default_surface_missing", "semantic_protocol")) else "failed"
            if report.error.code.startswith("scene_scale_") or report.error.code == "scene_edit_color_unknown":
                report.run_status = "blocked"
            if report.error.code == "scene_edit_color_unknown":
                report.error.clarification_question = "请提供明确的颜色名称或 #RRGGBB / #RRGGBBAA。"
            if report.error.clarification_question:
                report.run_status = "blocked"
                report.turn_status = TurnStatus.CLARIFICATION_REQUIRED
                report.clarification_question = report.error.clarification_question
            report.reply = report.error.clarification_question or report.error.message
            if session.sync_state == "unknown":
                report.scene_commit_status = "unknown"
        if session.scene is not None:
            report.scene_id, report.scene_version = session.scene.scene_id, session.scene.scene_version
        current_calls = getattr(self.provider,"calls",[])[calls_start:]
        planning_trace = self.pipeline.skill_planner.last_trace
        scene_edit = turn.scene_edit if turn is not None else None
        reference_specs = {ref.raw_value: ref for ref in (scene_edit.scene_refs if scene_edit is not None else [])}
        protocol_references = []
        if scene_edit is not None:
            for operation in scene_edit.operations:
                if operation.reference is None:
                    continue
                canonical = reference_specs.get(operation.reference)
                protocol_references.append({
                    "raw_reference": operation.reference,
                    "canonical_reference": canonical.canonical_value if canonical else operation.reference,
                    "reference_scope": canonical.scope.value if canonical else "entity_or_scene_object",
                    "kind": canonical.kind if canonical else None,
                })
        # A failed live v3 parse has no BrainTurn from which to infer the
        # parser stage.  Do not mislabel it as the legacy adapter: that made
        # current Qwen contract failures look like an old-format request.
        # Live Qwen uses task_understanding.v3.1 (and future v3.x revisions),
        # not the literal task_understanding.v3 string.  Treat the whole v3
        # family as canonical; otherwise successful v3.1 turns were mislabeled
        # as legacy_v2_adapter in the persisted diagnostics.
        if turn is not None and str(getattr(turn, "protocol_version", "")).startswith("task_understanding.v3"):
            parser_stage = "canonical_v3"
            protocol_version = "task_understanding.v3"
        elif stage == "understanding" and understanding_calls:
            parser_stage = "canonical_v3_rejected"
            protocol_version = "task_understanding.v3"
        else:
            parser_stage = "legacy_v2_adapter"
            protocol_version = getattr(turn, "protocol_version", "task_understanding.v2")
        report.metrics = {"understanding_calls":understanding_calls,
                          "skill_planning_calls":planning_trace.model_calls if planning_trace else 0,
                          "planner_requested":self.config.planner,
                          "planner_used":planning_trace.used_planner if planning_trace else None,
                          "command_operation_map": ((planning_trace.validation or {}).get("command_operation_map", [])
                                                    if planning_trace else []),
                          "vision_calls":sum(call.get("stage") == "vision_grounding" for call in current_calls),
                          "elapsed_seconds":time.monotonic()-started,
                          "model_calls":current_calls,
                          "protocol_version": protocol_version,
                          "parser_stage": parser_stage,
                          "semantic_protocol": {
                              "protocol_version": protocol_version,
                              "parser_stage": parser_stage,
                              "turn_kind": turn.turn_kind if turn is not None else None,
                              "scene_basis": scene_edit.scene_basis if scene_edit is not None else None,
                              "references": protocol_references,
                              "error_code": report.error.code if report.error is not None else None,
                          }}
        if report.error and report.error.details.get("task_graph_drafts"):
            report.metrics["task_graph_drafts"] = report.error.details["task_graph_drafts"]
        if result is not None and result.planner_trace is not None:
            report.metrics["planner_trace"] = result.planner_trace
        if result is not None and getattr(result, "selection_decisions", None):
            report.metrics["selection_decisions"] = list(result.selection_decisions)
        previous_config = getattr(session, "restored_config_fingerprint", None)
        if previous_config and previous_config != self.config_fingerprint:
            report.assumptions.append("configuration_changed_since_restore: confirmed scene retained; review deployment metadata")
        from .response_language import english_reply, language, query_reply
        report.response_language = language()
        if language() == "en-US":
            report.reply = (query_reply(result.scene_query_result) if result and result.scene_query_result
                            else english_reply(report.model_dump(mode="json")))
            if report.clarification_question:
                report.clarification_question = report.reply
        record = {"instruction":instruction, "provider":self.config.provider,
                  "turn_kind":report.turn_kind, "turn_status":report.turn_status,
                  "config":self.config_summary, "config_fingerprint":self.config_fingerprint,
                  "restored_config_fingerprint":previous_config,
                  "scene_source":report.scene_source, "before_version":before.scene_version if before else None,
                  "after_version":report.scene_version}
        if result is not None and result.scene_replacement is not None and result.scene_source_snapshot is not None:
            record.update(scene_basis="original", source_snapshot=result.scene_source_snapshot,
                          id_remap={str(k): v for k, v in result.scene_id_remap.items()})
        if result is not None and result.layout_plan is not None:
            record["layout_plan"] = result.layout_plan.model_dump(mode="json")
            if result.layout_resolution is not None:
                record["layout_resolution"] = result.layout_resolution.model_dump(mode="json")
        record.update(robot_setup=session.robot_setup.model_dump(mode="json") if session.robot_setup else None,
                      robot_setup_revision=session.robot_setup_revision)
        if result is not None and result.commands is not None:
            record["plan_binding"] = {
                "session_id": session_id,
                "request_id": request_id,
                "scene_id": result.commands.scene_id,
                "scene_version": result.commands.scene_version,
                "scene_sub_version": getattr(session.scene, "scene_sub_version", None),
                "scene_digest": self._scene_digest(session.scene),
                "platform_signature": self._platform_signature(session),
                "robot_setup_revision": session.robot_setup_revision,
                "profile_id": (session.robot_setup.profile_id if session.robot_setup is not None
                                else self.config.scene_robot_profile),
                "asset_catalog_revision": (self.pipeline.asset_catalog.revision
                                            if self.pipeline.asset_catalog is not None else None),
                "geometry_cache_revision": getattr(self.assets, "geometry_cache_metadata", {}).get("asset_tree_sha256"),
                "config_fingerprint": self.config_fingerprint,
            }
        secret = self.config.api_key.get_secret_value() if self.config.api_key else None
        if self.config.debug:
            if planning_trace is not None:
                debug.update(planning_trace.debug_payload())
                if planning_trace.model_calls and "raw_skill_plan" not in debug:
                    raw_values = getattr(self.provider, "last_raw_values", {})
                    raw_text = getattr(self.provider, "last_raw_text", {})
                    if "skill_planning" in raw_values:
                        debug["raw_skill_plan"] = raw_values["skill_planning"]
                    elif "skill_planning" in raw_text:
                        debug["raw_skill_plan"] = {"text": raw_text["skill_planning"]}
                    else:
                        debug["raw_skill_plan"] = {"available": False, "reason": "No model response received"}
            debug["model_calls"] = report.metrics["model_calls"]
            if len(getattr(self.provider, "calls", [])) > calls_start:
                debug["raw_model_response"] = json.dumps(
                    {"turn_id": getattr(self.provider, "turn_id", None),
                     **getattr(self.provider, "last_raw_text", {})}, ensure_ascii=False)
            if turn is not None:
                debug["brain_turn"] = turn.model_dump(mode="json")
                debug["semantic_protocol"] = {
                    "protocol_version": getattr(turn, "protocol_version", "task_understanding.v2"),
                    "turn_kind": turn.turn_kind,
                    "scene_basis": turn.scene_edit.scene_basis if turn.scene_edit is not None else None,
                    "scene_references": [ref.model_dump(mode="json") for ref in (turn.scene_edit.scene_refs if turn.scene_edit is not None else [])],
                }
                if turn.task_intent is not None:
                    debug["task_intent"] = turn.task_intent.model_dump(mode="json")
            if result is not None:
                for key in ("grounded_task", "skill_plan"):
                    value = getattr(result, key)
                    if value is not None:
                        debug[key] = value.model_dump(mode="json")
        report = BrainRunReport.model_validate(redact(report.model_dump(mode="json"), secret))
        from .session.publication_store import PublicationStore
        publication = PublicationStore(self.store.directory(session_id))
        publication_record = {"request_id": request_id, "session_id": session_id,
            "scene_commit_status": report.scene_commit_status, "scene_id": report.scene_id,
            "scene_version": report.scene_version, "snapshot_id": None, "publication_status": "pending",
            "checkpoint_revision": self.revisions.get(session_id, 0) + 1}
        if "plan_binding" in record:
            publication_record["plan_binding"] = record["plan_binding"]
        try:
            publication.write(publication_record)
            # Save the confirmed scene before freezing/publishing derived files.
            # A later crash must not cause the next turn to invent a new scene.
            self._save_session(session_id)
            if report.run_status == "success" and session.scene is not None and session.original_scene_manifest is None:
                self._capture_original(session_id, request_id=request_id, source=report.scene_source)
            self._save_session(session_id)
            publication_record["snapshot_id"] = session.original_scene_manifest.snapshot_id if session.original_scene_manifest else None
            publication.write(publication_record)
            published = self.writer.publish(report, scene=session.scene, result=result,
                                            request_record=redact(record, secret), debug=redact(debug, secret))
            publication_record["publication_status"] = "published"
            publication.write(publication_record)
            return published
        except Exception as exc:
            publication_record["publication_status"] = "failed"
            publication_record["snapshot_id"] = session.original_scene_manifest.snapshot_id if session.original_scene_manifest else None
            try:
                publication.write(publication_record)
            except Exception:
                report.assumptions.append("publication_status_not_durable: storage unavailable; inspect external platform before retry")
            report.run_status = "failed"
            report.delivery_status = "none"
            report.artifacts = {}
            report.error = BrainIssue(code="artifact_write_failed", stage="publication", message=str(exc))
            report.reply = "产物保存失败；场景提交状态：" + report.scene_commit_status
            report.assumptions.append("query_commit: get_publication_status(session_id, request_id); do not replay robot commands")
            return report

    @staticmethod
    def _issue(exc, stage):
        if isinstance(exc, BrainError):
            return exc.issue
        if isinstance(exc, QwenProviderError):
            if isinstance(exc.__cause__, BrainError):
                return exc.__cause__.issue
            code = exc.code
        elif isinstance(exc, ValidationError):
            code = "model_output_invalid" if stage == "understanding" else "validation_failed"
        elif isinstance(exc, ValueError) and ":" in str(exc):
            code = str(exc).split(":",1)[0]
        elif isinstance(exc, ValueError) and str(exc).replace("_", "").isalnum():
            code = str(exc)
        else:
            code = "internal_error"
        semantic_codes = ("semantic_", "scene_", "query_", "dialogue_", "grounding_", "motion_")
        provider_schema_codes = {
            "asset_choice_missing", "asset_catalog_key_invalid", "provider_output_schema_invalid",
            "vision_output_schema_invalid",
        }
        layout_geometry_codes = {
            "scene_layout_collision", "scene_layout_capacity_exceeded",
            "scene_layout_workspace_exceeded",
        }
        category = ("geometry_layout" if code in layout_geometry_codes else
                    "provider_output_schema" if code in provider_schema_codes else
                    "semantic_protocol" if code.startswith(semantic_codes) else
                    "provider" if code.startswith("provider_") or code == "model_output_invalid" else "internal")
        return BrainIssue(code=code, stage=stage, message=str(exc), category=category)
