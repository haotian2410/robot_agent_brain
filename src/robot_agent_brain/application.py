"""Application orchestration shared by APIs and terminal clients. Export only."""
import time
import uuid
import json
import re
import traceback
from .v4.truth import scene_arm_count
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
                fusion_router_url=self.config.fusion_router_url,
                fusion_router_model=self.config.fusion_router_model,
                fusion_router_weights=self.config.fusion_router_weights,
                fusion_evidence_dir=self.config.fusion_evidence_dir,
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
        editor_type = SceneEditor
        if self.config.semantic_bundle:
            from .semantic_planning.geometry import SemanticEditor
            editor_type = SemanticEditor
        editor = editor_type(self.assets, SceneLayoutPolicy(clearance_ratio=self.config.scene_layout_clearance_ratio,
                                                            grid_size=self.config.scene_layout_grid_size), seed=self.config.seed,
                             aliases=aliases, category_aliases=category_aliases,
                             default_scene_edit_assets=self.config.default_scene_edit_assets,
                             scale_policy=self.config.scale_policy(), scale_defaults=self.defaults,
                             table_metadata_ref=self.config.bootstrap_settings().get("default_table_metadata_ref"),
                             layout_interiors=layout_interiors,
                             prefer_edge_clearance=bool(self.config.fusion_router_url),
                             scene_reference_catalog=scene_reference_catalog)
        self.pipeline = BrainPipeline(provider, self.assets, scene_editor=editor,
                                      context_mode=getattr(self.config, "context_mode", "v2"),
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
        self.pipeline.v4_variant = (self.config.truth_variant
            if self.config.context_mode == "v3.1" and self.config.robot_planner == "v4" else None)
        if self.pipeline.v4_variant and getattr(provider, "fusion_router", None) is not None:
            provider.fusion_router.robot_layouts = True
            if self.config.light_weights or self.config.light_visual_weights:
                from .v4.light import LightPlanner
                provider.light = LightPlanner(self.config, provider.fusion_router)
            if self.config.direct_router_weights and self.config.context_mode == "v3.1":
                provider.fusion_router.enable_direct(
                    self.config.direct_router_weights, margin=self.config.direct_router_margin,
                    domain_margin=self.config.direct_router_domain_margin)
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
        from .semantics.recovery_frame import validate_reinterpreted_step
        validate_reinterpreted_step(turn, evidence, aliases=aliases, reference_catalog=reference_catalog)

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
        if not self.config.editor_scene_manifests:
            return None
        from .scene.component_access import SceneIndex
        from .scene.scene_graph import world_transform
        identifier = self.defaults.table_object_id
        try:
            actual, template = SceneIndex(session.scene), SceneIndex(self.bootstrapper.template_scene)
            if manifest is not None and manifest.source == "uploaded":
                scene_name = getattr(session.scene, "scene_name", None)
                manifests = self.config.editor_scene_manifests
                if scene_name not in manifests and self.config.asset_library_root:
                    from .adapters.ols_index import editor_scene_file
                    scene_name = editor_scene_file(self.config.asset_library_root, manifests, scene_name).stem
                configured = manifests.get(scene_name, [])
                # Platform manifests also cover kitchens and workbenches.
                # Their object at the default table ID might be a light!
                if (identifier in configured and set(configured) == set(manifest.platform_object_ids)
                        and actual.metadata_ref_properties(identifier) == template.metadata_ref_properties(identifier)):
                    return self.defaults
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
        from .reliability import current, AttemptExpired
        if current() is not None and current().expired:
            raise AttemptExpired("attempt_expired")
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
            if (prepared_turn is not None
                    and prepared_turn is (getattr(session, "fusion_context", None) or {}).get("direct_turn")
                    and getattr(self.provider, "fusion_task_id", None) is not None
                    and self.provider.fusion_task_id == getattr(session, "active_task_owner", None)):
                # The single U call ran under this very same web task before
                # leasing. Keep its raw response for the child audit artifact.
                self.provider.turn_id = request_id
            else:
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
                    fusion = getattr(self.pipeline.understanding, "fusion_router", None) is not None
                    from .semantics.spatial_phrases import requests_original_scene
                    include_original = not fusion or (
                        expected_turn_kind != "robot_task" and requests_original_scene(instruction))
                    predecessor = (getattr(session, "fusion_context", None) or {}).get("immediate_predecessor")
                    cd = (getattr(session, "fusion_context", None) or {}).get("cd")
                    turn = self.pipeline.understand_turn(instruction, scene=pending_import or session.scene,
                        dialogue=session.dialogue, arrangement_index=session.arrangement_index,
                        step_kind=expected_turn_kind,
                        **({"resolved_roles": cd.current.refs, **({"step_units":cd.current.step_units}
                           if getattr(cd.current,"step_units",None) else {})} if cd else
                           {"predecessor": predecessor} if fusion and predecessor and not pending_import else {}),
                        original_context=session.original_understanding_context() if include_original else None,
                        mode_context=session.mode_context() if not fusion or (getattr(self.pipeline, "v4_variant", None) and expected_turn_kind == "robot_task") else None)
                else:
                    from .contracts.turn import BrainTurn
                    turn = BrainTurn.model_validate(prepared_turn.model_dump(mode="json"))
                    if turn.instruction != instruction:
                        raise ValueError("prepared_turn_instruction_mismatch")
                    from .pipeline import _action_route_hint, _check_action_route
                    route = (expected_turn_kind if getattr(session, "fusion_context", None) is not None
                             else _action_route_hint(instruction))
                    turn = _check_action_route(turn, instruction, route)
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
            if (turn.status == "accepted" and
                    (getattr(session, "fusion_context", None) or {}).get("revision_action") == "grasp_only"):
                from .models.failure_context import hold_only_turn
                turn = hold_only_turn(turn)
            if turn.task_intent and self.config.semantic_bundle and turn.status == "accepted":
                from .semantic_planning.points import regional_targets
                regional_targets(turn.task_intent, instruction)
            report.turn_kind, report.turn_status = turn.turn_kind, turn.status
            if turn.status != "accepted":
                if pending_import is not None:
                    self._load_scene_object(session_id, pending_import)
                    report.scene_commit_status = "committed"
                report.run_status = "blocked"
                report.clarification_question = turn.clarification_question
                report.reply = (turn.clarification_question or "需要澄清任务。") \
                    if turn.status == "clarification_required" else (turn.clarification_question or "不支持该任务。")
            elif turn.task_intent and any(op.visual_target for op in turn.task_intent.operations):
                from .v4.runtime import visual_segment
                if not (self.config.light_weights or self.config.semantic_bundle) or session.scene is None:
                    raise ValueError("visual_preview_only")
                report.preview = visual_segment(self, session, turn, request_id)
                report.delivery_status = "preview_exported"
                report.run_status = "success"
                report.execution_capability = "unsupported"
                report.reply = "已保存整段任务及二维放置候选，未下发执行。"
            elif (getattr(self.pipeline, "v4_variant", None) and turn.task_intent and session.scene is not None
                  and scene_arm_count(session.scene) == 1
                  and any(op.task_type == "pour_water" for op in turn.task_intent.operations)):
                from .v4.compiler import preview_single_pour
                report.preview = preview_single_pour(self.pipeline, session, turn, session.scene, request_id)
                report.delivery_status = "preview_exported"
                report.run_status = "success"
                report.execution_capability = "unsupported"
                report.reply = "已生成单臂倾倒计划，当前控制接口不支持执行，整段未下发。"
            else:
                # A locked single-arm session can report the mode mismatch
                # even when its deployment has no dual-arm capability contract.
                if (self.config.fusion_router_url and turn.turn_kind == "robot_task"
                        and session.robot_setup is None):
                    from .planning.scene_arm_tasks import unsupported_arm_topology
                    unsupported = unsupported_arm_topology(pending_import or session.scene)
                    if unsupported:
                        reason, explanation = unsupported
                        raise BrainError("capability_unsupported", "planning", explanation,
                                         category="capability_unsupported", reason=reason)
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
                repair = getattr(session, "fusion_context", {})
                if (session.last_recovery_evidence is not None and not repair.get("after_repaired_step")
                        and not (prepared_turn is not None and prepared_turn is repair.get("amended_turn"))):
                    self._validate_recovery_u_conditions(turn, session.last_recovery_evidence,
                        aliases=self.pipeline.grounder.aliases,
                        reference_catalog=self.pipeline.grounder.scene_reference_catalog)
                session.check_turn(turn)
                if repair.get("cd") is not None:
                    repair["cd"].current.check_turn(turn)
                if pending_import is not None:
                    self._load_scene_object(session_id, pending_import)
                    report.scene_commit_status = "committed"
                    # All subsequent processing is against the acknowledged
                    # imported scene, not the temporary read-only candidate.
                    session = self.get_session(session_id)
                bindings = (repair.get("ordered_bindings")
                            if prepared_turn is not None and prepared_turn is repair.get("amended_turn") else None)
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
                        candidate, binding = self.robot_assembly.rebind_scene(
                            active_bootstrapper.template_scene, robot_asset=turn.robot_asset_switch.robot_asset,
                            gripper_asset=turn.robot_asset_switch.gripper_asset,
                            camera_asset=turn.robot_asset_switch.camera_asset,
                            next_object_id=max((o.object_id_in_scene for o in active_bootstrapper.template_scene.objects),
                                               default=-1) + 1)
                        candidate = candidate.initial_copy(randbits(self.config.scene_id_bits))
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
                            initial_layout = active_bootstrapper.template_scene.initial_copy(
                                randbits(self.config.scene_id_bits))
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
                if repair.get("cd") is not None:
                    from .context_v3.journal import capture
                    capture(session, result)
                if getattr(session, "fusion_context", None) is not None and turn.scene_edit:
                    from .session.fusion_memory import RelativeEdit
                    session.fusion_context["placement"] = RelativeEdit.from_result(turn, result)
                if (getattr(session, "fusion_context", None) is not None and result.commands
                        and turn.turn_kind == "robot_task" and not self.config.execution_enabled):
                    from .session.fusion_memory import ProposedPlacement
                    from .session.pending_proposal import PendingSequence, PendingTransfer
                    session.fusion_context["proposed_placement"] = ProposedPlacement.from_intent(turn.task_intent)
                    stamp = self._scene_digest(session.scene)
                    session.fusion_context["planned_group"] = PendingTransfer.from_result(turn, result, stamp)
                    session.fusion_context["planned_sequence"] = PendingSequence.from_result(turn, result, stamp)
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
            explain_issue(report.error, exc, session.scene, self.assets, turn=turn)
            from .grounding.scene_grounder import GroundingAmbiguous
            if (getattr(session, "fusion_context", None) is not None and turn is not None
                    and turn.status == "accepted" and isinstance(exc, GroundingAmbiguous)):
                session.fusion_context["awaiting_selection"] = (
                    turn, exc.entity.entity_id, [o.object_id_in_scene for o in exc.candidates])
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
        checkpointed = False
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
            checkpointed = True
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
            # The web task owns the result. Once the checked session is durable,
            # a missing *copy* of a committed edit or a reply cannot undo it.
            # A command or preview file IS the deliverable. Fail closed if it
            # was not published, or if the checkpoint itself was not saved.
            from .reliability import current
            attempt = current()
            if (attempt and checkpointed
                    and not report.preview and getattr(result, "commands", None) is None
                    and (report.delivery_status in {"answered", "session_controlled"}
                         or (report.delivery_status == "scene_updated"
                             and report.scene_commit_status == "committed")
                         or report.error)):
                report.artifacts = {}
                report.metrics["publication_warning"] = "artifact_write_failed"
                attempt.events.append({"component": "publication", "action": "warning",
                                       "reason": type(exc).__name__})
                return report
            report.run_status = "failed"
            report.delivery_status = "none"
            report.artifacts = {}
            report.preview = None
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
