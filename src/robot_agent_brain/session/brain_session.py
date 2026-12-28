from ..planning.scene_arm_tasks import dual_bindings
from ..contracts.camera import CameraRequest
from ..contracts.commands import ExecutionFeedback, canonical_commands
from ..contracts.scene import SceneConfig
from ..scene.scene_manager import SceneManager
from .dialogue_state import DialogueState
from .conversation_memory import ConversationMemory, StepLedgerEntry
from ..errors import SceneCommitRejected
from .edit_notifications import SceneEditNotifications


class BrainSession:
    """Local semantic state commits only after platform acknowledgement."""
    def __init__(self, scene, pipeline, platform, *, robot_profiles=None, reference_registry=None,
                 release_policy=None):
        self.edit_notifications = SceneEditNotifications()
        self.scene_manager = None
        self.scene_id_bits = 53
        self.seen_scene_object_ids = set()
        self.next_scene_object_id = 0
        self.pipeline, self.platform = pipeline, platform
        self.robot_profiles = robot_profiles
        # Application-owned sessions receive the published v0.2 policy.  A
        # missing policy is reserved for low-level assembly experiments and
        # legacy unit fixtures; HTTP/CLI/application entry points never omit it.
        self.release_policy = release_policy
        self.robot_assembly_adapter = None
        from ..scene.component_reference_registry import ComponentReferenceRegistry
        self.reference_registry = reference_registry or ComponentReferenceRegistry()
        self.dialogue = DialogueState()
        from ..scene.arrangement_index import ArrangementIndex
        self.arrangement_index = ArrangementIndex()
        self.layout_request_receipts = {}
        self.layout_id_reservations = {}
        self.persist_identity_reservation = None
        self.response_language = "zh-CN"
        self.conversation_memory = ConversationMemory()
        # A V3 web task can commit a single child before its outer turn is saved.
        # This is a recovery fence, never permission to retry that child.
        self.pending_conversation_turn_id: str | None = None
        # Durable pre-dispatch ledger for composite tasks.  It is checkpointed
        # before each child turn so a process loss cannot erase which step may
        # have had side effects.
        self.pending_step_ledger: list[StepLedgerEntry] = []
        self.composite_turn_records: list[dict] = []
        self.prefer_auto_resolve = False
        self.last_recovery_evidence = None
        self.session_action = None
        self.sync_state = "synchronized"
        self.session_phase = "setup"
        self.holding_object = None
        self.holding_by_arm = {}
        self.execution_checkpoint = None
        self.execution_reconciliation = None
        self.robot_setup = None
        self.robot_setup_revision = 0
        self.robot_mode_lock = None
        self.session_turn_index = 0
        self.first_accepted_turn_id = None
        self.first_robot_mode_turn_id = None
        self.mode_lifecycle_version = 1
        self.mode_migration_diagnostics = []
        self.platform_rebind_revision = 0
        self.robot_asset = None
        self.gripper_asset = None
        self.camera_asset = None
        self.execution_capability = "unknown"
        self.arm_states = None
        self.original_scene_manifest = None
        self.platform_object_ids = None
        self.original_store = None
        self.scene_reset_allowed = False
        self.session_phase = "setup"
        self.camera_id = None
        self.profile_object_map = None
        self.last_request_id = None
        self.last_exported_request = None
        self.exported_commands = {}
        self.stale_commands = {}
        self.dispatched_requests = set()
        self.pending_commands = None
        self.pending_execution_request = None
        # Ephemeral trusted context set by AgentService only after a task owns
        # the session lease.  It is intentionally not persisted or accepted
        # from natural-language/model payloads.
        self.active_task_owner = None
        self.active_task_browser = None
        self.recovery_context = None
        self.pending_step_ledger = []
        if scene is not None:
            self.initialize_scene(scene)

    @property
    def scene(self):
        return self.scene_manager.scene.model_copy(deep=True) if self.scene_manager else None

    def require_scene(self):
        if self.scene is None:
            raise ValueError("scene_required")
        return self.scene

    def initialize_scene(self, scene):
        if self.pending_execution_request is not None:
            raise ValueError("execution_pending")
        if self.robot_mode_lock is not None and self.robot_mode_lock.locked:
            raise ValueError("robot_mode_locked_scene_import")
        candidate = self._candidate_manager(scene)
        try:
            self._check_snapshot(self.platform.load_scene(candidate.scene), candidate.scene)
        except SceneCommitRejected:
            raise
        except Exception:
            self.sync_state = "unknown"
            raise
        self._commit_manager(candidate, user_edit=True)
        self.sync_state = "synchronized"
        self.session_phase = "setup"
        self.dialogue = DialogueState()
        self.holding_object = None
        self.holding_by_arm = {}
        self.execution_checkpoint = None
        # A generic import is not proof that the old deployed bindings still
        # apply. Restore/configuration paths must explicitly supply them again.
        self.robot_setup = None
        self.robot_mode_lock = None
        self.robot_setup_revision = 0
        self.platform_rebind_revision = 0
        self.robot_asset = None
        self.gripper_asset = None
        self.camera_asset = None
        self.execution_capability = "unknown"
        self.arm_states = None
        self.platform_object_ids = None
        self.profile_object_map = None
        self._invalidate_plans()
        self.last_exported_request = None
        self.last_request_id = None

        self.recovery_context = None

    @staticmethod
    def _confirmed_scene_view(scene):
        """Validate feedback without dropping lossless Scene display metadata."""
        from ..adapters.scene_file_codec import SceneFileCodec
        if hasattr(scene, "raw_document"):
            document = scene.raw_document()
            document.update(scene.model_dump(mode="json"))
        else:
            document = scene
        return SceneFileCodec().decode(document)

    def original_understanding_context(self):
        """Read immutable snapshot context without mixing in current membership."""
        if self.original_scene_manifest is None or self.original_store is None:
            return None
        from ..scene.arrangement_index import ArrangementIndex
        scene, manifest = self.original_store.load(self.original_scene_manifest)
        index = ArrangementIndex()
        for record in manifest.arrangement_records:
            index.put(record)
        context = self.pipeline._understanding_scene_context(scene, index)
        context["basis"] = "original"
        return context

    def _candidate_manager(self, scene):
        self._validate_identity_range(scene)
        current = {obj.object_id_in_scene for obj in self.scene.objects} if self.scene else set()
        incoming = {obj.object_id_in_scene for obj in scene.objects}
        retired = self.seen_scene_object_ids - current
        if incoming & retired:
            raise ValueError("scene_object_id_reused")
        return SceneManager(scene, seen_scene_object_ids=self.seen_scene_object_ids,
                            next_scene_object_id=self.next_scene_object_id)

    def _validate_identity_range(self, scene):
        limit = 2 ** self.scene_id_bits
        if scene.scene_id >= limit or scene.scene_version >= limit or any(o.object_id_in_scene >= limit for o in scene.objects):
            raise ValueError("scene_identity_range_unsupported")

    def accept_browser_scene(self, candidate, *, platform_object_ids, change_kind="scene_edit"):
        """Accept an editor snapshot, never execute/reset or confirm robot state."""
        from ..web.protocol import digest
        from ..scene.component_access import SceneIndex
        if change_kind not in {"scene_edit", "platform_rebind"}:
            raise ValueError("scene_change_kind_invalid")
        platform_rebind = change_kind == "platform_rebind"
        if platform_rebind and self.robot_mode_lock is not None and self.robot_mode_lock.locked:
            raise ValueError("robot_mode_locked_platform_rebind")
        if platform_rebind and self.release_policy is not None:
            self.release_policy.deny_dynamic_platform()
        if self.pending_execution_request is not None or self.sync_state != "synchronized":
            raise ValueError("browser_sync_execution_state_blocked")
        if platform_rebind and self.session_phase != "setup":
            raise ValueError("browser_platform_rebind_task_busy")
        self.reference_registry.validate_scene(candidate)
        manager = self._candidate_manager(candidate)
        known = {o.object_id_in_scene for o in candidate.objects}
        current = self.scene
        changed = (current is None or digest(current) != digest(candidate)
                   or (current is not None and (candidate.scene_id, candidate.scene_version,
                                                candidate.scene_sub_version) !=
                       (current.scene_id, current.scene_version, current.scene_sub_version)))
        # A first browser bootstrap has no established robot/platform binding.
        # Stale in-memory execution fields must not prevent importing the
        # initial scene (this can happen after a failed process recovery or a
        # browser reconnect).  Once a scene is established, keep the safety
        # gate: an active/unknown carrying state must never be overwritten by
        # a browser snapshot.
        if changed and current is not None and (self.holding_object is not None or (self.arm_states and any(
                not a.state_known or a.holding_object is not None for a in self.arm_states.arms.values()))):
            raise ValueError("browser_sync_robot_not_idle")
        manifest_ids = set(platform_object_ids)
        if platform_rebind and self.robot_assembly_adapter is not None:
            # The browser's manifest can still contain a pedestal that the
            # newly selected arm no longer uses.  Re-derive the effective
            # platform set from the OLS assembly before validating it; this is
            # limited to platform_rebind and cannot make a normal scene edit
            # bypass the manifest check.
            manifest_ids = self.robot_assembly_adapter.platform_object_ids(
                candidate, previous=manifest_ids
            )
        if not manifest_ids <= known:
            raise ValueError("scene_platform_manifest_invalid")
        if current is not None:
            if candidate.scene_id != current.scene_id:
                raise ValueError("browser_new_session_required")
            candidate_pair = (candidate.scene_version, candidate.scene_sub_version)
            current_pair = (current.scene_version, current.scene_sub_version)
            if platform_rebind:
                manifest_ids = self._validate_platform_rebind_scope(
                    current, candidate, self.robot_assembly_adapter)
                if candidate_pair != (current_pair[0], current_pair[1] + 1):
                    raise ValueError("browser_platform_rebind_revision_invalid")
                if self.robot_assembly_adapter is None:
                    raise ValueError("browser_platform_rebind_adapter_missing")
                binding = self.robot_assembly_adapter.scene_binding(candidate)
                if not binding.get("robot_asset"):
                    raise ValueError("browser_platform_rebind_arm_missing")
                # ``manifest_ids`` is now derived by the shared scope
                # validator from the trusted before snapshot.  Do not compare
                # it with a browser-supplied manifest or candidate-derived
                # role set a second time; that would re-admit ordinary IDs.
            if self.session_phase == "agent_owned" and candidate_pair[0] == current_pair[0] and candidate_pair[1] > current_pair[1]:
                raise ValueError("manual_edit_forbidden")
            if candidate_pair < current_pair or (candidate_pair == current_pair and changed):
                raise ValueError("browser_scene_version_conflict")
            old_index, new_index = SceneIndex(current), SceneIndex(candidate)
            for obj in current.objects:
                identifier = obj.object_id_in_scene
                # A platform rebind is the explicit, atomic exception to the
                # normal MetadataRef immutability rule.  The adapter has
                # already validated that the replacement is a robot,
                # gripper, or camera asset and that the platform object set
                # is unchanged.  Ordinary browser edits must still use a new
                # object id for any asset replacement.
                if (not platform_rebind and identifier in known
                        and old_index.metadata_ref_properties(identifier) != new_index.metadata_ref_properties(identifier)):
                    raise ValueError("browser_asset_replacement_requires_new_id")
                if identifier in (self.platform_object_ids or set()) and not platform_rebind:
                    if identifier not in known:
                        raise ValueError("browser_platform_rebind_required")
                    def static(value):
                        data = value.model_dump(mode="json")
                        for c in data["components"]:
                            if c["component_type"] == "RobotDriver":
                                c["properties"].pop("now_joint_positions_rad", None)
                        return data
                    if static(obj) != static(new_index.object(identifier)):
                        raise ValueError("browser_platform_rebind_required")
            old_ids = {o.object_id_in_scene for o in current.objects}
            if any(i < self.next_scene_object_id for i in known - old_ids):
                raise ValueError("scene_object_id_reused")
            if any(SceneIndex(candidate).robot_driver(i) is not None for i in known - old_ids):
                raise ValueError("browser_platform_rebind_required")
        self._check_snapshot(self.platform.adopt(candidate), candidate)
        manager.next_scene_object_id = max(manager.next_scene_object_id, self.platform.next_object_id)
        self._commit_manager(manager, user_edit=True)
        if current is None:
            self.platform_object_ids = set(platform_object_ids)
        elif platform_rebind and self.robot_assembly_adapter is not None:
            # Use the same trusted scope that validated the candidate; never
            # carry a browser-supplied all-object manifest forward.
            self.platform_object_ids = set(manifest_ids)
        if changed:
            if any(i not in known for i in self.dialogue.last_entity_ids):
                self.dialogue.incomplete_focus_set = True
            self.dialogue.last_entity_ids = [i for i in self.dialogue.last_entity_ids if i in known]
            if self.dialogue.last_entity_id not in known:
                self.dialogue.last_entity_id = None
            self._invalidate_plans()
            self.last_exported_request = self.last_request_id = None
        if platform_rebind:
            binding = self.robot_assembly_adapter.scene_binding(candidate)
            self.robot_asset = binding.get("robot_asset")
            self.gripper_asset = binding.get("gripper_asset")
            self.camera_asset = binding.get("camera_asset")
            self.platform_rebind_revision += 1
            self.execution_capability = self._platform_execution_capability(candidate)
            self.robot_setup = None
            self.robot_setup_revision += 1
            if self.robot_mode_lock is not None and self.robot_mode_lock.mode == "single":
                self.robot_mode_lock = self.robot_mode_lock.model_copy(update={
                    "profile_id": "default_single", "setup_revision": self.robot_setup_revision})
            self.arm_states = None
            self.profile_object_map = None
            self._invalidate_plans()
            self.last_exported_request = self.last_request_id = None
        return changed

    def _platform_execution_capability(self, scene=None):
        return self._execution_capability_detail(scene)[0]

    def _execution_capability_detail(self, scene=None):
        """Return ``(capability, reason)`` for planning on this platform.

        Single-arm support is deliberately model-agnostic: the control runtime
        resolves the URDF and joint table from the imported scene, so the gate
        counts arms and then requires that arm's OLS driver to describe the
        scene it was assembled into.  A platform name is never a capability
        claim.  Dual-arm deployments still need an explicit ``RobotProfile``;
        OLS assembly metadata alone proves display only.

        Neither a missing ``robot_asset`` binding nor an arm the reader cannot
        count blocks a task.  The catalog match only adds joint-table validation
        when it is available, and an unreadable scene is not evidence that the
        platform cannot act -- refusing on it turned every freshly imported scene
        into ``platform_unbound``, which is a Brain-side guess about a control-side
        fact.
        """
        scene = scene or self.scene
        if scene is None or self.robot_assembly_adapter is None:
            return "unsupported", "platform_unbound"
        arms = self.robot_assembly_adapter.classify_scene(scene).get("arm", [])
        if not arms:
            # An unresolvable OLS reference is not a missing arm.  Count the objects
            # that actually carry an active RobotDriver component instead.
            from ..scene.component_access import SceneIndex
            index = SceneIndex(scene)
            drivers = [(obj.object_id_in_scene, index.robot_driver(obj.object_id_in_scene))
                       for obj in scene.objects]
            arms = [(object_id, None) for object_id, driver in drivers
                    if driver is not None and getattr(driver, "role", None) != "passive"]
        if dual_bindings(scene):
            return "supported", ""
        if len(arms) > 1:
            return "unsupported", f"single_arm_required: scene_has_{len(arms)}_arms"
        if self.robot_profiles and self.robot_profiles.profiles:
            for profile in self.robot_profiles.profiles.values():
                try:
                    profile.validate_scene(scene)
                except Exception:
                    continue
                if profile.setup.mode == "single":
                    return "supported", ""
            return "unsupported", "no_registered_profile_matches_scene"
        if not self.robot_asset or not arms:
            # Nothing further can be compared: either the platform was never bound to
            # a catalog entry, or the scene declares no arm this reader can count.  A
            # scene with no readable arm is not a capability claim -- the control
            # builds its robot from the same document and owns that refusal.
            return "supported", ""
        try:
            expected = self.robot_assembly_adapter.resolve(self.robot_asset, role="arm")
            from ..scene.component_access import SceneIndex
            actual = SceneIndex(scene).robot_driver(arms[0][0])
            expected_driver = expected.driver or {}
            from ..contracts.scene import ordered_joint_names
            expected_sequence = ordered_joint_names(expected_driver.get("joint_sequence", []))
            if actual is None:
                return "unsupported", "scene_robot_driver_missing"
            actual_sequence = [str(name) for name in actual.joint_sequence]
            if actual_sequence != expected_sequence:
                return "unsupported", ("joint_sequence_mismatch: scene="
                                       + ",".join(actual_sequence) + " ols=" + ",".join(expected_sequence))
            expected_limits = {str(name): tuple(float(item) for item in values)
                               for name, values in (expected_driver.get("joint_limits") or {}).items()}
            actual_limits = {str(name): tuple(float(item) for item in values)
                             for name, values in (actual.joint_limits or {}).items()}
            if actual_limits != expected_limits:
                differing = sorted(name for name in set(expected_limits) | set(actual_limits)
                                   if expected_limits.get(name) != actual_limits.get(name))
                return "unsupported", "joint_limits_mismatch: " + ",".join(differing)
        except Exception as exc:
            return "unsupported", f"assembly_check_failed: {type(exc).__name__}: {exc}"
        return "supported", ""

    def _commit_manager(self, manager, *, user_edit=False):
        if user_edit:
            # A version-only save is not an edit. Compare lossless documents so
            # browser edits to components outside the typed view are included.
            def contents(scene):
                document = scene.raw_document()
                document.pop("scene_version", None)
                document.pop("scene_sub_version", None)
                return document

            if self.scene_manager is None or contents(self.scene_manager.scene) != contents(manager.scene):
                self.edit_notifications.revision += 1
        self.scene_manager = manager
        self.seen_scene_object_ids = set(manager.seen_scene_object_ids)
        self.next_scene_object_id = manager.next_scene_object_id

    @staticmethod
    def _check_snapshot(snapshot, expected):
        if not snapshot.accepted:
            raise ValueError(snapshot.error or "scene_platform_rejected_patch")
        if (snapshot.scene_id, snapshot.scene_version, snapshot.scene_sub_version) != (
                expected.scene_id, expected.scene_version, expected.scene_sub_version):
            raise ValueError("scene_platform_snapshot_mismatch")

    def _validate_platform_rebind_scope(self, before, candidate, adapter):
        """Reject ordinary browser edits hidden inside a platform rebind."""
        before_by_id = {obj.object_id_in_scene: obj for obj in before.objects}
        candidate_by_id = {obj.object_id_in_scene: obj for obj in candidate.objects}
        classified = adapter.classify_scene(before)
        trusted = {identifier for role in ("arm", "gripper", "camera")
                   for identifier, _ in classified.get(role, [])}
        from ..scene.component_access import SceneIndex
        before_index = SceneIndex(before)
        trusted.update(identifier for identifier in before_by_id
                       if before_index.metadata_type(identifier) == "robot"
                       and (before_index.semantic(identifier) is not None
                            and before_index.semantic(identifier).category in {"support", "pedestal", "robot_support"}))
        # Existing platform IDs are trusted from the before snapshot.  Do not
        # let candidate Semantic.category turn an ordinary object into a
        # platform object. New IDs are admitted only for an OLS gripper
        # attached to a trusted arm or an OLS-declared support/pedestal.
        approved = set(trusted)
        candidate_roles = adapter.classify_scene(candidate)
        candidate_index = SceneIndex(candidate)
        for role in ("gripper", "prop"):
            for identifier, _asset in candidate_roles.get(role, []):
                if identifier in before_by_id:
                    continue
                if role == "gripper":
                    attachment = candidate_index.component(identifier, "RobotAttachment")
                    if attachment is None or attachment.properties.get("parent_object_id") not in trusted:
                        continue
                elif not (candidate_index.semantic(identifier) is not None
                           and candidate_index.semantic(identifier).category in {"support", "pedestal", "robot_support"}):
                    continue
                approved.add(identifier)
        # Previously trusted platform objects may be deliberately removed by
        # the target assembly (for example an UR5e pedestal when switching to
        # Piper).  They remain in the approved scope for deletion checks.
        scope = approved | trusted
        for identifier in (set(before_by_id) | set(candidate_by_id)) - scope:
            old = before_by_id.get(identifier)
            new = candidate_by_id.get(identifier)
            if old is None or new is None or old.model_dump(mode="json") != new.model_dump(mode="json"):
                raise ValueError("browser_platform_rebind_scope_invalid")
        if not (approved - trusted) <= set(candidate_by_id):
            raise ValueError("browser_platform_rebind_platform_ids_invalid")
        for identifier in set(candidate_by_id) - set(before_by_id):
            if identifier not in approved:
                raise ValueError("browser_platform_rebind_object_not_allocated")
        return approved & set(candidate_by_id)

    def rebind_platform_assets(self, adapter, request, *, owner_task_id=None):
        if self.robot_mode_lock is not None and self.robot_mode_lock.locked:
            raise ValueError("robot_mode_locked_platform_rebind")
        """Atomically apply an OLS robot/gripper/camera assembly change."""
        if self.release_policy is not None:
            self.release_policy.deny_dynamic_platform()
        owner = getattr(self, "active_task_owner", None)
        if self.pending_execution_request is not None:
            raise ValueError("platform_rebind_task_busy")
        if self.session_phase == "agent_owned" and (owner is None or owner_task_id != owner):
            raise ValueError("platform_rebind_task_busy")
        if self.sync_state != "synchronized" or self.recovery_context is not None:
            raise ValueError("platform_rebind_sync_state_blocked")
        scene = self.require_scene()
        candidate, binding = adapter.rebind_scene(
            scene, robot_asset=request.robot_asset, gripper_asset=request.gripper_asset,
            camera_asset=request.camera_asset, next_object_id=self.next_scene_object_id)
        if binding.get("noop"):
            return binding
        validated_platform_ids = self._validate_platform_rebind_scope(scene, candidate, adapter)
        manager = self._candidate_manager(candidate)
        try:
            # ScenePlatformPort has one explicit keyword contract.  A
            # platform that does not implement platform_rebind must fail
            # before any write rather than being retried as a normal edit.
            snapshot = self.platform.load_scene(candidate, change_kind="platform_rebind")
            self._check_snapshot(snapshot, candidate)
        except SceneCommitRejected:
            raise
        except Exception:
            self.sync_state = "unknown"
            raise
        self._commit_manager(manager, user_edit=True)
        # A platform swap may add or remove the OLS pedestal while arm,
        # gripper and camera ids remain stable.  Keep the session manifest in
        # lock-step with that candidate so the next browser report is not
        # rejected for carrying a stale pedestal id.
        self.platform_object_ids = set(validated_platform_ids)
        self.platform_rebind_revision += 1
        self.robot_asset = binding.get("robot_asset")
        self.gripper_asset = binding.get("gripper_asset")
        self.camera_asset = binding.get("camera_asset")
        self.execution_capability = self._platform_execution_capability(candidate)
        # A platform resource change invalidates any previous planning profile and commands.
        self.robot_setup = None
        self.robot_setup_revision += 1
        if self.robot_mode_lock is not None and self.robot_mode_lock.mode == "single":
            self.robot_mode_lock = self.robot_mode_lock.model_copy(update={
                "profile_id": "default_single", "setup_revision": self.robot_setup_revision})
        self.arm_states = None
        self.profile_object_map = None
        self._invalidate_plans()
        self.last_exported_request = None
        self.last_request_id = None
        self.sync_state = "synchronized"
        self.session_phase = "setup"
        return binding

    def apply_scene_patch(self, patch):
        if self.pending_execution_request is not None:
            raise ValueError("execution_pending")
        if self.robot_setup is not None and self.robot_setup.mode == "dual":
            if self.arm_states is None:
                raise ValueError("robot_runtime_state_unknown")
            self.arm_states.require_idle(self.robot_setup)
        candidate = self._candidate_manager(self.require_scene())
        candidate_scene = candidate.apply_patch(patch)
        self._validate_identity_range(candidate_scene)
        carry = None
        if getattr(self, "fusion_context", None) is not None and (
                self.holding_object is not None or any(v is not None for v in self.holding_by_arm.values())):
            from .execution_checkpoint import after_local_edit
            carry = after_local_edit(self, candidate_scene)
        try:
            snapshot = self.platform.apply_patch(patch)
        except SceneCommitRejected:
            raise
        except Exception:
            self.sync_state = "unknown"
            raise
        try:
            self._check_snapshot(snapshot, candidate_scene)
        except Exception:
            self.sync_state = "unknown"
            raise
        self.sync_state = "synchronized"
        self._commit_manager(candidate, user_edit=True)
        if carry is not None:
            self.execution_checkpoint = carry
        self._invalidate_plans()
        return self.scene

    def capture(self, request=None):
        self.require_scene()
        frame = self.platform.capture(request or CameraRequest())
        if (frame.scene_id, frame.scene_version, frame.scene_sub_version) != (
                self.scene.scene_id, self.scene.scene_version, self.scene.scene_sub_version):
            raise ValueError("camera_frame_scene_mismatch")
        return frame

    def _capture_arm_assignment(self):
        from ..planning.arm_assignment_resolver import visual_arm_labels
        arm_ids = tuple(visual_arm_labels(self.scene, self.robot_setup).values())
        return self.capture(CameraRequest(arm_instance_ids=arm_ids))

    def run_task(self, request_id, instruction):
        if self.session_action == "close":
            raise ValueError("session_closed")
        turn = self.pipeline.understand_turn(instruction, scene=self.scene, dialogue=self.dialogue,
                                           arrangement_index=self.arrangement_index, mode_context=self.mode_context())
        return self.process_turn(request_id, turn)

    def mode_context(self):
        confirmed = {}
        if self.sync_state == "synchronized" and self.pending_execution_request is None:
            if self.arm_states:
                confirmed = {side: arm.holding_object for side, arm in self.arm_states.arms.items() if arm.state_known}
            elif self.holding_by_arm:
                confirmed = dict(self.holding_by_arm)
            elif self.holding_object is not None:
                confirmed["single"] = self.holding_object
        return {"confirmed_holding": confirmed, "locked": bool(self.robot_mode_lock and self.robot_mode_lock.locked),
                **({"arm_states": self.arm_states.model_dump(mode="json")["arms"]}
                   if self.robot_setup and self.robot_setup.mode == "dual" and self.arm_states else {}),
                "decision": self.robot_mode_lock.model_dump(mode="json") if self.robot_mode_lock else None,
                "deployment": self.robot_setup.model_dump(mode="json") if self.robot_setup else None,
                "robot_setup_revision": self.robot_setup_revision,
                "first_robot_mode_turn_id": self.first_robot_mode_turn_id}

    def check_turn(self, turn):
        if self.robot_mode_lock is not None:
            self.robot_mode_lock.check_setup(self.robot_setup, self.robot_setup_revision)
            self.robot_mode_lock.check_request(turn.robot_setup_request)
        arrangement = getattr(turn, "arrangement_spec", None)
        original_requested = ((turn.scene_edit is not None and turn.scene_edit.scene_basis == "original")
                              or (arrangement is not None and arrangement.basis == "original"))
        if original_requested and self.original_scene_manifest is None:
            raise ValueError("original_scene_unavailable")
        if turn.turn_kind == "robot_task" and self.robot_asset is not None \
                and self.scene is not None and self.robot_assembly_adapter is not None:
            # Only a platform this session has actually read can be refused here.
            # A session with no scene, no assembly adapter or no catalog binding is
            # *unknown*, not unsupported, and refusing on unknown turned every fresh
            # scene into ``platform_unbound``: the control side reads the same
            # document and owns that judgment.  A bound platform is different -- its
            # joint table is a claim this Brain already made.
            capability, reason = self._execution_capability_detail()
            if capability != "supported" and not (self.robot_setup is not None and self.robot_setup.mode == "dual"):
                raise ValueError("capability_unsupported" + (": " + reason if reason else ""))
        if turn.robot_asset_switch is not None:
            if self.release_policy is not None:
                self.release_policy.deny_dynamic_platform()
        if turn.robot_setup_request is not None:
            if self.robot_profiles is None:
                raise ValueError("robot_setup_profile_not_registered")
            self.robot_profiles.resolve(turn.robot_setup_request)
        elif turn.robot_asset_switch is not None:
            # A platform switch is checked by the release policy above and,
            # in experimental fixtures, handled by the assembly path.  It is
            # not a legacy robot task and must not require a task profile.
            pass
        elif (turn.turn_kind == "robot_task" and self.robot_setup is None and dual_bindings(self.scene)
              and not (self.robot_mode_lock and self.robot_mode_lock.mode == "single")):
            if any(oid is not None for oid in self.holding_by_arm.values()):
                from .execution_checkpoint import for_dispatch
                for_dispatch(self)
        elif (turn.turn_kind == "robot_task" and turn.task_intent is not None
                and turn.task_intent.requires_dual
                and not (self.robot_mode_lock and self.robot_mode_lock.locked)):
            from ..contracts.robot_setup import RobotSetupRequest
            if self.robot_profiles is None:
                raise ValueError("robot_setup_profile_not_registered")
            self.robot_profiles.resolve(RobotSetupRequest(mode="dual"))
        elif self.robot_setup is None or self.robot_setup.mode != "dual":
            if ((self.robot_setup is not None and self.robot_setup.mode == "single")
                    or (self.robot_mode_lock is not None and self.robot_mode_lock.locked and self.robot_mode_lock.mode == "single")) and turn.task_intent is not None:
                if turn.robot_setup_request is None:
                    turn.task_intent.require_single_arm_compatible()
            else:
                turn.require_legacy_execution()
        elif turn.turn_kind in {"scene_edit", "scene_layout"}:
            if self.arm_states is None:
                raise ValueError("robot_runtime_state_unknown")
            self.arm_states.require_idle(self.robot_setup)
        if self.session_action == "close":
            raise ValueError("session_closed")
        if self.sync_state != "synchronized" and turn.turn_kind != "session_control":
            raise ValueError("scene_sync_unknown")
        if self.pending_execution_request is not None and turn.turn_kind != "session_control":
            raise ValueError("execution_pending")
        if self.session_action == "pause" and (turn.session_control is None or turn.session_control.action not in {"resume", "close"}):
            raise ValueError("session_paused")

    def process_turn(self, request_id, turn, *, bindings_override=None, edit_defaults=None):
        if turn.turn_kind != "scene_layout" or turn.status != "accepted":
            return self._process_turn_once(request_id, turn, bindings_override=bindings_override,
                                           edit_defaults=edit_defaults)
        from ..web.protocol import digest
        from ..pipeline import BrainResult
        fingerprint = self._layout_fingerprint(turn)
        receipt = self.layout_request_receipts.get(request_id)
        if receipt is not None:
            if receipt["fingerprint"] != fingerprint:
                raise ValueError("scene_layout_request_conflict")
            self.check_turn(turn)
            if self.scene is None or digest(self.scene) != receipt["scene_digest"]:
                raise ValueError("scene_layout_request_stale")
            # Publication already happened. In particular do not call
            # _accept_result, observe dialogue or allocate IDs a second time.
            return BrainResult.model_validate_json(receipt["result_json"]).model_copy(
                update={"planner_trace": __import__("json").loads(receipt.get("planner_trace_json", "null"))})
        try:
            result = self._process_turn_once(request_id, turn, bindings_override=bindings_override,
                                             edit_defaults=edit_defaults)
        finally:
            self._retire_layout_reservation(request_id)
        if result.status == "accepted":
            self._remember_layout_request(request_id, turn, result)
        return result

    @staticmethod
    def _layout_fingerprint(turn):
        import hashlib
        import json
        return hashlib.sha256(json.dumps(turn.model_dump(mode="json"),
            sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()

    def _remember_layout_request(self, request_id, turn, result):
        from ..web.protocol import digest
        self.layout_request_receipts[request_id] = {
            "fingerprint": self._layout_fingerprint(turn),
            "scene_digest": digest(self.require_scene()), "result_json": result.model_dump_json(),
            "planner_trace_json": __import__("json").dumps(result.planner_trace, ensure_ascii=False),
        }

    def _reserve_layout_ids(self, request_id, count, minimum):
        """Advance the existing allocator before constructing candidate objects.

        A failed request keeps its reservation. Retrying it needs publication
        reconciliation or a new request ID, not reuse of its transient IDs.
        """
        if request_id in self.layout_id_reservations:
            raise ValueError("scene_layout_request_reserved")
        start = max(self.next_scene_object_id, minimum)
        end = start + count
        if type(count) is not int or not 1 <= count <= 1000 or end > 2 ** self.scene_id_bits:
            raise ValueError("scene_identity_range_unsupported")
        self.layout_id_reservations[request_id] = [start, end]
        self.next_scene_object_id = end
        if self.scene_manager is not None:
            self.scene_manager.next_scene_object_id = end
        if self.persist_identity_reservation is not None:
            # Failure stops before candidate construction; never continue with
            # an allocation whose durability could not be established.
            self.persist_identity_reservation()
        return start

    def _retire_layout_reservation(self, request_id):
        reservation = self.layout_id_reservations.get(request_id)
        if reservation is not None:
            self.seen_scene_object_ids.update(range(*reservation))
            if self.scene_manager is not None:
                self.scene_manager.seen_scene_object_ids.update(range(*reservation))

    def process_composite_turn(self, request_id, task, *, edit_defaults=None):
        """Execute parsed scene phases then re-ground a robot plan on their commit.

        No understanding or Control execution occurs here. The application owns
        checkpointing and publication of the returned results/phase ledger.
        """
        from ..contracts.composite_turn import CompositeTask, CompositePhase, CompositeTurnRecord
        from ..web.protocol import digest
        task = CompositeTask.model_validate(task)
        if any(record["turn_id"] == request_id for record in self.composite_turn_records):
            raise ValueError("composite_request_already_recorded")
        record = CompositeTurnRecord(turn_id=request_id, phases=[CompositePhase(
            phase_id=f"phase-{i+1}", kind=phase.turn_kind, status="pending",
            request_id=f"{request_id}-phase-{i+1}") for i, phase in enumerate(task.phases)])
        self.composite_turn_records.append(record.model_dump(mode="json"))
        results = []
        for index, turn in enumerate(task.phases):
            phase = record.phases[index]
            scene = self.require_scene()
            phase.scene_version_before, phase.scene_digest_before = scene.scene_version, digest(scene)
            try:
                result = self.process_turn(phase.request_id, turn, edit_defaults=edit_defaults)
                # Grounding/planning use process_turn's current scene, never
                # a cached pre-edit binding or predicted object ID.
                if turn.turn_kind == "robot_task":
                    commands = result.commands
                    if (commands is None or commands.scene_id != self.scene.scene_id
                            or commands.scene_version != self.scene.scene_version):
                        raise ValueError("composite_commands_scene_mismatch")
                    command_digest = getattr(commands, "scene_digest", None)
                    if command_digest != digest(self.scene):
                        raise ValueError("composite_commands_digest_mismatch")
                results.append(result)
                phase.prompt_route = (result.planner_trace or {}).get("robot_mode", {}).get("prompt_route")
                phase.status = "planned" if turn.turn_kind == "robot_task" else "committed"
            except Exception as exc:
                phase.status = "failed"
                phase.error_code = getattr(exc, "code", None) or str(exc).split(":", 1)[0]
                for remaining in record.phases[index+1:]:
                    remaining.status = "skipped"
                # Do not publish commands from this failed planning phase.
                self.exported_commands.pop(phase.request_id, None)
                if self.last_exported_request == phase.request_id:
                    self.last_exported_request = None
                raise
            finally:
                if self.robot_mode_lock is not None:
                    phase.mode = self.robot_mode_lock.mode
                    phase.profile_id = self.robot_mode_lock.profile_id
                    phase.robot_setup_revision = self.robot_mode_lock.setup_revision
                phase.scene_version_after = self.scene.scene_version if self.scene is not None else None
                phase.scene_digest_after = digest(self.scene) if self.scene is not None else None
                self.composite_turn_records[-1] = record.model_dump(mode="json")
        return results

    def run_composite_task(self, request_id, instruction, *, edit_defaults=None):
        task = self.pipeline.understand_composite(instruction, scene=self.require_scene(), dialogue=self.dialogue,
                                                arrangement_index=self.arrangement_index, mode_context=self.mode_context())
        return self.process_composite_turn(request_id, task, edit_defaults=edit_defaults)

    def _process_turn_once(self, request_id, turn, *, bindings_override=None, edit_defaults=None):
        # A first robot task can select a registered default dual deployment;
        # non-robot turns never decide mode, and no physical binding is guessed.
        if (turn.turn_kind == "robot_task" and turn.robot_setup_request is None
                and turn.task_intent is not None and turn.task_intent.requires_dual
                and not dual_bindings(self.scene)
                and not (self.robot_mode_lock and self.robot_mode_lock.locked)
                and (self.robot_setup is None or self.robot_setup.mode != "dual")):
            from ..contracts.robot_setup import RobotSetupRequest
            turn = turn.model_copy(update={"robot_setup_request": RobotSetupRequest(mode="dual")})
        self.check_turn(turn)
        # Reuse a persisted opt-in source/actor choice when a failure-chain
        # continuation retries the same task.  The Grounder still validates
        # that the ID exists and satisfies the current scene; if it was
        # deleted or the scene branch changed, it fails instead of selecting a
        # replacement object.
        effective_bindings = dict(bindings_override or {})
        chain = self.conversation_memory.active_failure_chain
        if self.prefer_auto_resolve and chain is not None and chain.state.value in {"waiting_user", "resolving"}:
            for decision in chain.selection_decisions:
                if decision.policy == "auto" and decision.chosen_ids:
                    effective_bindings.setdefault(decision.entity_role, list(decision.chosen_ids))
        if turn.robot_asset_switch is not None:
            if self.robot_assembly_adapter is None:
                raise ValueError("robot_assembly_adapter_unavailable")
            from ..pipeline import BrainResult
            binding = self.rebind_platform_assets(self.robot_assembly_adapter, turn.robot_asset_switch,
                                                  owner_task_id=getattr(self, "active_task_owner", None))
            return self._accept_result(request_id, BrainResult(turn_kind=turn.turn_kind, platform_rebind=binding))
        if turn.robot_setup_request is not None:
            return self._process_setup_turn(request_id, turn, bindings_override=effective_bindings)
        if turn.arrangement_spec is not None and turn.arrangement_spec.basis == "original":
            if self.original_store is None:
                raise ValueError("original_scene_unavailable")
            result = None

            def layout(original):
                nonlocal result
                current_turn = turn.model_copy(update={"arrangement_spec":
                    turn.arrangement_spec.model_copy(update={"basis": "current"})})
                from ..scene.arrangement_index import ArrangementIndex
                original_index = ArrangementIndex()
                for record in self.original_scene_manifest.arrangement_records:
                    original_index.put(record.model_copy(deep=True))
                from ..semantics.layout_selection import bind_existing_category
                current_turn = bind_existing_category(current_turn, original, self.pipeline)
                original_record = original_index.validate_operation(current_turn.arrangement_spec, original,
                    selector=self.pipeline.scene_editor.selector)
                next_id = max(self.next_scene_object_id,
                              max((o.object_id_in_scene for o in original.objects), default=-1) + 1)
                result = self.pipeline.process_turn(
                    request_id, current_turn, original, edit_defaults=edit_defaults,
                    arrangement_record=original_record,
                    reserve_layout_ids=lambda count, minimum: self._reserve_layout_ids(request_id, count, minimum),
                    next_scene_object_id=next_id)
                return SceneManager(original, next_scene_object_id=next_id).apply_patch(result.scene_patch)

            remapped = self.derive_original_scene(
                self.original_store, layout, reset_allowed=self.scene_reset_allowed)
            resolution = result.layout_resolution.model_copy(update={
                "scene_id": remapped.scene.scene_id,
                "scene_version": remapped.scene.scene_version,
                "instance_ids": [remapped.id_map[i] for i in result.layout_resolution.instance_ids],
                "slot_bindings": {slot: remapped.id_map[i]
                                  for slot, i in result.layout_resolution.slot_bindings.items()},
            })
            final = result.model_copy(update={
                "scene_patch": None, "scene_replacement": remapped.scene,
                "scene_source_snapshot": self.original_scene_manifest.snapshot_id,
                "scene_id_remap": remapped.id_map, "layout_resolution": resolution,
                "focus_object_ids": [remapped.id_map[i] for i in (result.focus_object_ids or [])],
            })
            # derive_original_scene already published the replacement. Only
            # record its remapped bindings/focus here; never apply its old patch.
            return self._accept_result(request_id, final)
        if turn.scene_edit is not None and turn.scene_edit.scene_basis == "original":
            from ..pipeline import BrainResult
            if self.original_store is None:
                raise ValueError("original_scene_unavailable")
            if any(e.dialogue_ref or e.dialogue_ref_set for e in turn.scene_edit.entities):
                raise ValueError("original_scene_dialogue_reference_ambiguous")
            result = None
            def edit(original):
                nonlocal result
                result = self.pipeline.scene_editor.edit_result(
                    self.pipeline.bound_edit(turn, original).model_copy(update={"scene_basis": "current"}), original,
                    defaults=edit_defaults,
                    next_scene_object_id=max(self.next_scene_object_id, max((o.object_id_in_scene for o in original.objects), default=-1)+1))
                return SceneManager(original, next_scene_object_id=max(self.next_scene_object_id,
                    max((o.object_id_in_scene for o in original.objects), default=-1)+1)).apply_patch(result.patch)
            remapped = self.derive_original_scene(self.original_store, edit, reset_allowed=self.scene_reset_allowed)
            final = BrainResult(turn_kind="scene_edit", scene_replacement=remapped.scene,
                scene_source_snapshot=self.original_scene_manifest.snapshot_id, scene_id_remap=remapped.id_map,
                focus_object_ids=[remapped.id_map[i] for i in result.focus_object_ids],
                assumptions=result.assumptions)
            return self._accept_result(request_id, final)
        profile = None
        arrangement_record = None
        if turn.arrangement_spec is not None:
            from ..semantics.layout_selection import bind_existing_category
            turn = bind_existing_category(turn, self.require_scene(), self.pipeline)
            arrangement_record = self.arrangement_index.validate_operation(turn.arrangement_spec, self.require_scene(),
                selector=self.pipeline.scene_editor.selector, dialogue=self.dialogue)
        if self.robot_setup is not None:
            from ..contracts.robot_setup import RobotSetupRequest
            if self.robot_profiles is None:
                raise ValueError("robot_setup_profile_not_registered")
            profile = self.robot_profiles.resolve(RobotSetupRequest(mode=self.robot_setup.mode, profile_id=self.robot_setup.profile_id))
            profile.validate_scene(self.require_scene(), self.robot_setup)
            profile = profile.model_copy(update={"setup": self.robot_setup.model_copy(deep=True)})
        result = self.pipeline.process_turn(request_id, turn, self.scene,
                                           locked_robot_mode=self.robot_mode_lock.mode if self.robot_mode_lock and self.robot_mode_lock.locked else None,
                                           dialogue=self.dialogue, capture=self.capture,
                                           assignment_capture=self._capture_arm_assignment,
                                           held_object=self.holding_object, holding_by_arm=self.holding_by_arm, bindings_override=effective_bindings, edit_defaults=edit_defaults,
                                           seen_scene_object_ids=self.seen_scene_object_ids,
                                           next_scene_object_id=self.next_scene_object_id,
                                           reserve_layout_ids=lambda count, minimum: self._reserve_layout_ids(request_id, count, minimum),
                                           arrangement_record=arrangement_record,
                                           robot_profile=profile, robot_setup_revision=self.robot_setup_revision, arm_states=self.arm_states,
                                           prefer_auto_resolve=self.prefer_auto_resolve)
        return self._accept_result(request_id, result)

    def _process_setup_turn(self, request_id, turn, *, bindings_override=None):
        from ..pipeline import BrainResult
        from ..contracts.robot_setup import RobotSetupRequest
        target = self.robot_profiles.resolve(turn.robot_setup_request)
        if self.robot_mode_lock is not None:
            self.robot_mode_lock.check_request(turn.robot_setup_request)
        if self.robot_setup is None or self.profile_object_map is None:
            raise ValueError("robot_setup_current_mapping_unavailable")
        if request_id in self.exported_commands or request_id in self.dispatched_requests:
            raise ValueError("request_id_reused")
        if target.setup.profile_id == self.robot_setup.profile_id:
            if turn.turn_kind == "robot_config":
                return self._accept_result(request_id, BrainResult(
                    turn_kind="robot_config", robot_setup_changed=self.robot_setup), accepted_setup=True)
            return self.process_turn(request_id, turn.model_copy(update={"robot_setup_request": None}), bindings_override=bindings_override)
        if (self.robot_mode_lock is not None and self.robot_mode_lock.locked) or self.exported_commands or self.stale_commands or self.dispatched_requests or self.pending_execution_request is not None:
            raise ValueError("robot_setup_change_after_first_turn_unsupported")
        old = self.robot_profiles.resolve(RobotSetupRequest(mode=self.robot_setup.mode, profile_id=self.robot_setup.profile_id))
        anchors = target.platform_object_ids - target.robot_object_ids
        if set(target.platform_roles.values()) != anchors:
            raise ValueError("robot_setup_platform_roles_incomplete")
        bindings = {}
        for role, identifier in target.platform_roles.items():
            if role not in old.platform_roles or old.platform_roles[role] not in self.profile_object_map:
                raise ValueError("robot_setup_platform_role_unbound: " + role)
            bindings[identifier] = self.profile_object_map[old.platform_roles[role]]
        def plan(prepared, state, revision):
            return self.pipeline.process_turn(request_id, turn.model_copy(update={"robot_setup_request": None}), prepared.scene,
                dialogue=self.dialogue, bindings_override=bindings_override,
                robot_profile=target.model_copy(update={"setup": prepared.setup}),
                robot_setup_revision=revision, arm_states=state)
        prepared, result = self.switch_robot_setup(target, platform_bindings=bindings,
            plan_candidate=plan if turn.turn_kind == "robot_task" else None)
        if result is None:
            return self._accept_result(request_id, BrainResult(
                turn_kind="robot_config", robot_setup_changed=prepared.setup, robot_setup_was_changed=True), accepted_setup=True)
        result = result.model_copy(update={"robot_setup_changed": prepared.setup, "robot_setup_was_changed": True})
        return self._accept_result(request_id, result)

    def bind_imported_profile(self, profile):
        """Bind an explicitly configured imported scene; not a robot replacement.

        Initial state is a deployment declaration, not measured Control evidence.
        Absence remains unknown and blocks planning/dispatch.
        """
        from ..contracts.robot_setup import RobotRuntimeState, ArmRuntimeState
        if (self.robot_mode_lock is not None and self.robot_mode_lock.locked) or self.robot_setup is not None or self.pending_execution_request is not None or self.holding_object is not None:
            raise ValueError("robot_profile_binding_requires_fresh_import")
        profile.validate_scene(self.require_scene())
        self.robot_setup = profile.setup.model_copy(deep=True)
        self.robot_setup_revision = 1
        from ..contracts.robot_mode_lock import RobotModeLock
        self.robot_mode_lock = RobotModeLock(mode=self.robot_setup.mode,
            profile_id=self.robot_setup.profile_id, source="scene", setup_revision=1)
        self.profile_object_map = dict(profile.bound_object_map or {i: i for i in profile.platform_object_ids})
        self.platform_object_ids = set(self.profile_object_map.values())
        self.arm_states = (profile.initial_state.model_copy(deep=True) if profile.initial_state is not None else
                           RobotRuntimeState(arms={side: ArmRuntimeState(state_known=False) for side in self.robot_setup.arms}))

    def switch_robot_setup(self, target_profile, *, platform_bindings, plan_candidate=None):
        """Prepare, optionally plan, then ACK and commit the robot-only candidate."""
        if (self.robot_mode_lock is not None and self.robot_mode_lock.locked) or self.exported_commands or self.stale_commands or self.dispatched_requests or self.pending_execution_request is not None:
            if self.robot_setup is not None and target_profile.setup.mode != self.robot_setup.mode:
                raise ValueError("robot_mode_locked")
            raise ValueError("robot_setup_change_after_first_turn_unsupported")
        from ..scene.robot_setup_manager import RobotSetupManager
        from ..contracts.robot_setup import RobotSetupRequest, RobotRuntimeState, ArmRuntimeState
        if self.pending_execution_request is not None:
            raise ValueError("execution_pending")
        if self.sync_state != "synchronized" or self.session_action in {"pause", "close"}:
            raise ValueError("session_not_ready_for_robot_switch")
        if self.robot_setup is None or self.robot_profiles is None or self.profile_object_map is None:
            raise ValueError("robot_setup_current_mapping_unavailable")
        if self.arm_states is None:
            raise ValueError("robot_runtime_state_unknown")
        self.arm_states.require_idle(self.robot_setup)
        current_profile = self.robot_profiles.resolve(RobotSetupRequest(mode=self.robot_setup.mode, profile_id=self.robot_setup.profile_id))
        if not current_profile.robot_object_ids <= set(self.profile_object_map):
            raise ValueError("robot_setup_current_mapping_unavailable")
        prepared = RobotSetupManager(reference_registry=self.reference_registry).prepare(self.require_scene(),
            current_robot_ids={self.profile_object_map[i] for i in current_profile.robot_object_ids},
            target_profile=target_profile, platform_bindings=platform_bindings, next_object_id=self.next_scene_object_id)
        initial = (target_profile.initial_state.model_copy(deep=True) if target_profile.initial_state is not None else
                   RobotRuntimeState(arms={side: ArmRuntimeState(state_known=False) for side in prepared.setup.arms}))
        revision = self.robot_setup_revision + 1
        # No live mutation before the entire optional task plan is validated.
        result = plan_candidate(prepared, initial, revision) if plan_candidate is not None else None
        if plan_candidate is not None:
            from ..web.protocol import digest
            if result.status != "accepted" or result.commands is None:
                raise ValueError("robot_setup_candidate_plan_not_accepted")
            commands = result.commands
            canonical_commands(commands)
            if (commands.scene_id, commands.scene_version) != (prepared.scene.scene_id, prepared.scene.scene_version):
                raise ValueError("commands_scene_binding_mismatch")
            if getattr(commands, "scene_digest", None) not in (None, digest(prepared.scene)):
                raise ValueError("commands_scene_binding_mismatch")
            if getattr(commands, "robot_setup_revision", revision) != revision:
                raise ValueError("commands_robot_setup_revision_mismatch")
        manager = self._candidate_manager(prepared.scene)
        try:
            loader = getattr(self.platform, "configure_initial_robot_mode", None)
            if loader is None:
                raise SceneCommitRejected("initial_robot_mode_transaction_unsupported")
            self._check_snapshot(loader(prepared.scene), prepared.scene)
        except SceneCommitRejected:
            raise
        except Exception:
            self.sync_state = "unknown"
            raise
        self._commit_manager(manager, user_edit=True)
        self.robot_setup = prepared.setup
        surviving = {obj.object_id_in_scene for obj in prepared.scene.objects}
        focus = self.dialogue.last_entity_ids or ([self.dialogue.last_entity_id] if self.dialogue.last_entity_id is not None else [])
        if any(identifier not in surviving for identifier in focus):
            self.dialogue.incomplete_focus_set = True
        self.dialogue.last_entity_ids = [identifier for identifier in focus if identifier in surviving]
        self.dialogue.last_entity_id = self.dialogue.last_entity_ids[0] if len(self.dialogue.last_entity_ids) == 1 else None
        self.robot_setup_revision = revision
        from ..contracts.robot_mode_lock import RobotModeLock
        self.robot_mode_lock = RobotModeLock(mode=prepared.setup.mode,
            profile_id=prepared.setup.profile_id, setup_revision=revision,
            source="first_turn")
        self.arm_states = initial
        self.holding_object = None
        self.holding_by_arm = {}
        self.execution_checkpoint = None
        self.platform_object_ids = (set(self.platform_object_ids or ()) - {self.profile_object_map[i] for i in current_profile.robot_object_ids}) | prepared.robot_object_ids
        self.profile_object_map = dict(prepared.template_id_map)
        self._invalidate_plans()
        self.last_exported_request = None
        self.last_request_id = None
        self.sync_state = "synchronized"
        return prepared, result

    def confirm_robot_state(self, state, *, scene_id, scene_version, robot_setup_revision, source="external"):
        """Explicit external confirmation after import/reset; never a model guess."""
        from ..contracts.robot_setup import RobotRuntimeState
        if self.pending_execution_request is not None:
            raise ValueError("execution_pending")
        if self.sync_state != "synchronized" or self.robot_setup is None:
            raise ValueError("robot_state_confirmation_requires_synchronized_scene")
        scene = self.require_scene()
        if (scene_id, scene_version, robot_setup_revision) != (scene.scene_id, scene.scene_version, self.robot_setup_revision):
            raise ValueError("robot_state_confirmation_stale")
        if source not in {"external", "simulated"}:
            raise ValueError("execution_feedback_source_invalid")
        state = RobotRuntimeState.model_validate(state.model_dump() if hasattr(state, "model_dump") else state)
        if set(state.arms) != set(self.robot_setup.arms):
            raise ValueError("robot_runtime_arm_mapping_invalid")
        held = [a.holding_object for a in state.arms.values() if a.holding_object is not None]
        if not set(held) <= {o.object_id_in_scene for o in scene.objects} or len(held) != len(set(held)):
            raise ValueError("robot_state_confirmation_holding_invalid")
        self.arm_states = state.model_copy(deep=True)
        self.holding_object = state.arms["single"].holding_object if self.robot_setup.mode == "single" else None
        self.last_feedback_source = source
        # Old plans were derived from different initial state evidence.
        self._invalidate_plans()
        self.last_exported_request = None
        self.last_request_id = None

    def reconcile_scene_and_robot_state(self, *, confirmed_scene, confirmed_arms,
                                        source_request_id, robot_setup_revision, source="external"):
        """Trusted adapter API, not natural-language confirmation or execution.

        The adapter must authenticate its measurements. This in-process API
        validates provenance/versions but is not an authentication boundary.
        """
        from ..contracts.robot_setup import RobotRuntimeState
        if confirmed_scene is None:
            raise ValueError("authoritative_scene_required")
        if source not in {"external", "simulated"}:
            raise ValueError("execution_feedback_source_invalid")
        if self.pending_execution_request is not None:
            raise ValueError("execution_pending")
        context = self.recovery_context
        if (context is None or source_request_id != context.request_id
                or source_request_id not in self.dispatched_requests or source != context.source):
            raise ValueError("execution_recovery_source_unproven")
        if (self.robot_setup is None or self.robot_setup.mode != "dual"
                or robot_setup_revision != self.robot_setup_revision
                or robot_setup_revision != context.robot_setup_revision):
            raise ValueError("execution_robot_setup_mismatch")
        scene = self.require_scene()
        candidate = self._confirmed_scene_view(confirmed_scene)
        if candidate.scene_id != context.scene_id or candidate.scene_version < context.minimum_scene_version:
            raise ValueError("execution_recovery_scene_mismatch")
        self._validate_execution_scene(candidate, kind="recovery")
        known = {o.object_id_in_scene for o in candidate.objects}
        state = RobotRuntimeState.model_validate(confirmed_arms.model_dump() if hasattr(confirmed_arms, "model_dump") else confirmed_arms)
        if set(state.arms) != set(self.robot_setup.arms) or any(not a.state_known for a in state.arms.values()):
            raise ValueError("robot_runtime_state_unknown")
        held = [a.holding_object for a in state.arms.values() if a.holding_object is not None]
        if not set(held) <= known or len(held) != len(set(held)):
            raise ValueError("robot_state_confirmation_holding_invalid")
        manager = self._candidate_manager(candidate)
        # Once platform I/O begins, a timeout may mean it accepted the load.
        # Keep provenance and unknown state for retry; never claim rollback.
        self.sync_state = "unknown"
        self.recovery_context = context.model_copy(update={"minimum_scene_version": candidate.scene_version})
        self._check_snapshot(self.platform.load_scene(candidate), candidate)
        self._commit_manager(manager)
        self.arm_states = state.model_copy(deep=True)
        self.sync_state = "synchronized"
        self.last_feedback_source = source
        self.recovery_context = None
        self._invalidate_plans()
        self.last_exported_request = None
        self.last_request_id = None

    def derive_original_scene(self, original_store, transform, *, reset_allowed=False):
        """Commit a validated edit of the immutable original via one platform load.

        This is a scene-platform reset, not physical robot execution. The edit
        callback must perform its own geometry checks before returning a Scene.
        Restored arms remain unknown until the external platform confirms state.
        """
        from secrets import randbits
        from ..scene.id_remapper import remap_scene
        from ..contracts.robot_setup import RobotRuntimeState, ArmRuntimeState
        if not reset_allowed:
            raise ValueError("original_scene_reset_not_permitted")
        if self.pending_execution_request is not None:
            raise ValueError("execution_pending")
        if self.sync_state != "synchronized" or self.session_action in {"pause", "close"}:
            raise ValueError("session_not_ready_for_scene_reset")
        if self.holding_object is not None:
            raise ValueError("robot_runtime_holding_object")
        if self.robot_setup is not None:
            if self.arm_states is None:
                raise ValueError("robot_runtime_state_unknown")
            self.arm_states.require_idle(self.robot_setup)
        if self.original_scene_manifest is None:
            raise ValueError("original_scene_unavailable")
        original, manifest = original_store.load(self.original_scene_manifest)
        if self.robot_setup is None and self.robot_setup_revision:
            raise ValueError("original_scene_current_robot_assembly_merge_unsupported")
        if (self.robot_mode_lock is not None and self.robot_mode_lock.locked
                and ((manifest.robot_setup is None) != (self.robot_setup is None)
                     or (manifest.robot_setup is not None and
                         (manifest.robot_setup.mode, manifest.robot_setup.profile_id) !=
                         (self.robot_setup.mode, self.robot_setup.profile_id)))):
            raise ValueError("original_scene_current_robot_assembly_merge_unsupported")
        from ..adapters.scene_file_codec import SceneFileCodec
        transformed = transform(original.model_copy(deep=True))
        edited_document = transformed.raw_document()
        edited_document.update(transformed.model_dump(mode="json"))
        edited = SceneFileCodec().decode(edited_document)
        # Original is an immutable content snapshot, not an immutable robot
        # assembly.  Re-inject the currently confirmed OLS arm/gripper/camera
        # before remapping IDs so a Piper/UR10 session does not silently jump
        # back to the UR5e platform when it derives a new branch.
        platform_manifest = set(manifest.platform_object_ids)
        if self.robot_assembly_adapter is not None and any(
                value is not None for value in (self.robot_asset, self.gripper_asset, self.camera_asset)):
            edited, _ = self.robot_assembly_adapter.rebind_scene(
                edited, robot_asset=self.robot_asset, gripper_asset=self.gripper_asset,
                camera_asset=self.camera_asset)
            payload = edited.raw_document()
            payload["scene_sub_version"] = 0
            edited = SceneFileCodec().decode(payload)
            platform_manifest = self.robot_assembly_adapter.platform_object_ids(
                edited, previous=platform_manifest
            )
        identifier = randbits(self.scene_id_bits)
        while identifier in {original.scene_id, self.require_scene().scene_id}:
            identifier = randbits(self.scene_id_bits)
        remapped = remap_scene(edited, new_scene_id=identifier, next_object_id=self.next_scene_object_id,
                              reference_registry=self.reference_registry,
                               robot_setup=manifest.robot_setup)
        if not platform_manifest <= set(remapped.id_map):
            raise ValueError("original_scene_platform_object_removed")
        manager = self._candidate_manager(remapped.scene)
        from ..scene.arrangement_index import ArrangementIndex
        from ..scene.scene_graph import world_transform
        restored_arrangements = ArrangementIndex()
        for record in manifest.arrangement_records:
            if not set(record.slot_bindings.values()) <= set(remapped.id_map):
                # A group whose members were removed/replaced cannot retain
                # stale bindings. Layout replacement records its new members
                # only after this transaction is acknowledged.
                continue
            bindings = {slot: remapped.id_map[oid] for slot, oid in record.slot_bindings.items()}
            restored_arrangements.put(record.model_copy(update={
                "scene_id": remapped.scene.scene_id, "scene_version": remapped.scene.scene_version,
                "slot_bindings": bindings,
                "world_positions": {slot: tuple(world_transform(remapped.scene, oid).position[:2])
                                    for slot, oid in bindings.items()}}))
        try:
            self._check_snapshot(self.platform.load_scene(remapped.scene), remapped.scene)
        except SceneCommitRejected:
            raise
        except Exception:
            self.sync_state = "unknown"
            raise
        self._commit_manager(manager, user_edit=True)
        self.arrangement_index = restored_arrangements
        self.robot_setup = remapped.robot_setup
        self.profile_object_map = ({int(k): remapped.id_map[v] for k, v in manifest.profile_object_map.items()}
                                   if manifest.profile_object_map is not None else None)
        self.robot_setup_revision = self.robot_setup_revision + 1 if remapped.robot_setup is not None else 0
        if self.robot_mode_lock is not None and self.robot_setup is not None:
            from ..contracts.robot_mode_lock import RobotModeLock
            self.robot_mode_lock = RobotModeLock.model_validate({
                **self.robot_mode_lock.model_dump(), "mode": self.robot_setup.mode,
                "profile_id": self.robot_setup.profile_id,
                "setup_revision": self.robot_setup_revision})
        self.arm_states = (RobotRuntimeState(arms={side: ArmRuntimeState(state_known=False) for side in remapped.robot_setup.arms})
                           if remapped.robot_setup is not None else None)
        self.platform_object_ids = {remapped.id_map[i] for i in platform_manifest}
        if self.robot_assembly_adapter is not None:
            binding = self.robot_assembly_adapter.scene_binding(remapped.scene)
            self.robot_asset = binding.get("robot_asset")
            self.gripper_asset = binding.get("gripper_asset")
            self.camera_asset = binding.get("camera_asset")
            self.execution_capability = self._platform_execution_capability(remapped.scene)
        self.dialogue = DialogueState()
        self._invalidate_plans()
        self.last_exported_request = None
        self.last_request_id = None
        self.sync_state = "synchronized"
        return remapped

    def process_initial_edit_turn(self, request_id, turn, scene, *, bindings_override, edit_defaults, profile=None):
        try:
            return self._process_initial_edit_turn_once(request_id, turn, scene,
                bindings_override=bindings_override, edit_defaults=edit_defaults, profile=profile)
        finally:
            self._retire_layout_reservation(request_id)

    def _process_initial_edit_turn_once(self, request_id, turn, scene, *, bindings_override, edit_defaults, profile=None):
        """Validate bootstrap + all edits in memory, then publish exactly once."""
        self.check_turn(turn)
        if self.scene is not None or turn.turn_kind not in {"scene_edit", "scene_layout"} or turn.status != "accepted":
            raise ValueError("initial_edit_turn_required")
        next_id = max(self.next_scene_object_id, max((o.object_id_in_scene for o in scene.objects), default=-1)+1)
        result = self.pipeline.process_turn(request_id, turn, scene,
            bindings_override=bindings_override, edit_defaults=edit_defaults,
            reserve_layout_ids=lambda count, minimum: self._reserve_layout_ids(request_id, count, minimum),
            seen_scene_object_ids=self.seen_scene_object_ids, next_scene_object_id=next_id)
        candidate = SceneManager(scene, next_scene_object_id=next_id).apply_patch(result.scene_patch)
        document = candidate.raw_document()
        document.update(scene_version=1, scene_sub_version=0)
        # OLS templates may include display metadata outside the typed Scene
        # view. Preserve it through the lossless parser, as normal commits do.
        from ..contracts.scene import parse_scene_document
        candidate = parse_scene_document(document, uint32=False).view
        if profile is not None:
            profile.validate_scene(candidate)
        self.initialize_scene(candidate)
        if profile is not None:
            self.bind_imported_profile(profile)
        result = result.model_copy(update={"scene_patch": None, "scene_replacement": candidate})
        if turn.turn_kind == "scene_layout":
            result = result.model_copy(update={"layout_resolution": result.layout_resolution.model_copy(
                update={"scene_id": candidate.scene_id, "scene_version": candidate.scene_version})})
            result = self._accept_result(request_id, result)
            self._remember_layout_request(request_id, turn, result)
            return result
        return self._accept_result(request_id, result)

    def process_initial_robot_turn(self, request_id, turn, scene, *, bindings_override, profile=None):
        """Plan against a prospective bootstrap; load it only after validation.

        Bootstrap supplies complete instance bindings, so this path needs no
        rendered vision fallback. Never load a scene for a failed planner.
        """
        self.check_turn(turn)
        if self.scene is not None or turn.turn_kind != "robot_task" or turn.status != "accepted":
            raise ValueError("initial_robot_turn_required")
        if profile is not None:
            request = turn.robot_setup_request
            if request is not None and (request.mode != profile.setup.mode
                    or request.profile_id not in {None, profile.setup.profile_id}):
                raise ValueError("robot_setup_profile_mode_mismatch")
            from ..contracts.robot_setup import RobotRuntimeState, ArmRuntimeState
            profile.validate_scene(scene)
            state = profile.initial_state or RobotRuntimeState(arms={side: ArmRuntimeState(state_known=False) for side in profile.setup.arms})
            result = self.pipeline.process_turn(request_id, turn.model_copy(update={"robot_setup_request": None}), scene,
                bindings_override=bindings_override, robot_profile=profile, robot_setup_revision=1, arm_states=state)
        else:
            result = self.pipeline.process_turn(request_id, turn, scene, bindings_override=bindings_override)
        self.initialize_scene(scene)
        if profile is not None:
            self.bind_imported_profile(profile)
            self.robot_mode_lock = self.robot_mode_lock.model_copy(update={
                "source": "first_turn" if turn.robot_setup_request is not None else "default"})
        return self._accept_result(request_id, result)

    def _invalidate_plans(self):
        """Move current plans to audit history after a successful Scene commit."""
        if self.exported_commands:
            self.stale_commands.update(self.exported_commands)
            self.exported_commands.clear()
        self.last_exported_request = None
        self.last_request_id = None

    def _accept_result(self, request_id, result, *, accepted_setup=False):
        if result.status != "accepted":
            return result
        if self.session_action == "pause":
            if result.session_action is None or result.session_action.action not in {"resume", "close"}:
                raise ValueError("session_paused")
        if result.commands is not None:
            ctx = getattr(self, "fusion_context", None) or {}
            if "direct_turn" in ctx and getattr(self, "active_task_owner", None) is not None:
                from ..context_v3.manifest.direct import verify_result
                verify_result(ctx, result)
            if self.scene is not None:
                from ..web.protocol import digest
                committed_digest = digest(self.scene)
                commands = result.commands
                if (commands.scene_id != self.scene.scene_id
                        or commands.scene_version != self.scene.scene_version
                        or getattr(commands, "scene_digest", None) not in (None, committed_digest)):
                    raise ValueError("commands_scene_binding_mismatch")
                result = result.model_copy(update={"commands": commands.model_copy(
                    update={"scene_digest": committed_digest})})
            # Atomic commands are scene-bound.  Attach the resolved OLS arm
            # assembly at the last Brain-owned boundary so the bridge/control
            # path cannot silently use its default UR5e configuration.
            if getattr(result.commands, "schema_version", None) == "2.0" and self.scene is not None:
                # Lightweight semantic fixtures may deliberately omit a robot;
                # preserve their historical command-only behavior.  A real web
                # execution is gated earlier by the platform capability check,
                # so an initialized platform never silently loses this context.
                runtime_context = result.commands.runtime_context
                if self.robot_assembly_adapter is not None:
                    try:
                        assembly = self.robot_assembly_adapter.execution_context(self.scene)
                    except ValueError:
                        assembly = None
                    if assembly is not None:
                        runtime_context = {**(runtime_context or {}), **assembly}
                from .execution_checkpoint import for_dispatch
                checkpoint = for_dispatch(self)
                if checkpoint is not None:
                    runtime_context = dict(runtime_context or {}, execution_checkpoint=checkpoint)
                if runtime_context is not None:
                    result = result.model_copy(update={
                        "commands": result.commands.model_copy(update={"runtime_context": runtime_context})
                    })
            if request_id in self.exported_commands or request_id in self.dispatched_requests:
                raise ValueError("request_id_reused")
            self.exported_commands[request_id] = canonical_commands(result.commands)
            self.last_exported_request = request_id
            self.last_request_id = request_id
        if result.scene_patch is not None:
            held_ids = {self.holding_object, *self.holding_by_arm.values()} - {None}
            if any(op.object_id_in_scene in held_ids for op in result.scene_patch.operations):
                raise ValueError("scene_edit_held_object_conflict")
            self.apply_scene_patch(result.scene_patch)
        if getattr(result, "layout_resolution", None) is not None:
            from ..scene.arrangement_index import ArrangementRecord
            resolution = result.layout_resolution
            self.arrangement_index.put(ArrangementRecord(
                arrangement_id=resolution.arrangement_id,
                scene_id=resolution.scene_id,
                scene_version=resolution.scene_version,
                slot_bindings=resolution.slot_bindings,
                slot_assets=resolution.slot_assets,
                world_positions=resolution.world_positions,
                planner_revision=getattr(result.layout_plan, "planner_revision", None),
                effective_seed=getattr(result.layout_plan, "effective_seed", None),
            ))
        if result.session_action is not None:
            self.session_action = result.session_action.action
        self.session_turn_index += 1
        if self.first_accepted_turn_id is None:
            self.first_accepted_turn_id = request_id
        decides_mode = ((result.turn_kind == "robot_task" and result.commands is not None)
                        or accepted_setup)
        if decides_mode and not (self.robot_mode_lock and self.robot_mode_lock.locked):
            from ..contracts.robot_mode_lock import RobotModeLock
            setup = self.robot_setup
            native = setup is None and dual_bindings(self.scene)
            self.robot_mode_lock = RobotModeLock(
                mode=setup.mode if setup else "dual" if native else "single",
                profile_id=setup.profile_id if setup else "scene_dual" if native else "default_single",
                source=self.robot_mode_lock.source if self.robot_mode_lock else "default",
                setup_revision=self.robot_setup_revision).accept(self.session_turn_index)
            self.first_robot_mode_turn_id = request_id
        if self.robot_mode_lock is not None:
            route = (self.robot_mode_lock.prompt_route if result.commands is not None else None)
            result = result.model_copy(update={"planner_trace": {
                **(result.planner_trace or {}), "robot_mode": {
                    "mode": self.robot_mode_lock.mode,
                    "profile_id": self.robot_mode_lock.profile_id,
                    "robot_setup_revision": self.robot_mode_lock.setup_revision,
                    "prompt_route": route,
                    "locked_at_turn": self.robot_mode_lock.locked_at_turn,
                    "locked": self.robot_mode_lock.locked,
                    "first_robot_mode_turn_id": self.first_robot_mode_turn_id,
                }}})
        self.dialogue.remember(result, self.scene, request_id, self.conversation_memory.max_recent_turns)
        return result

    def prepare_sequence_execution_envelope(self, commands, skill_contract, *, session_id):
        """Validate a prospective execution binding; never authorizes dispatch.

        A future negotiated adapter must additionally establish a durable
        pending record before its first external call. mark_dispatched remains
        closed for 4.1 until that adapter and reconciliation exist.
        """
        from ..contracts.execution_v41 import ExecutionEnvelopeV41
        from ..contracts.control_skill_contract import ControlSkillContract
        from ..contracts.robot_setup import RobotSetupRequest
        if self.pending_execution_request is not None or self.sync_state != "synchronized":
            raise ValueError("execution_pending_or_state_unknown")
        if self.session_action in {"pause", "close"} or self.execution_reconciliation is not None:
            raise ValueError("session_not_ready_for_dispatch")
        if not (self.robot_mode_lock and self.robot_mode_lock.locked and self.robot_mode_lock.mode == "dual"):
            raise ValueError("execution_v41_mode_not_locked")
        self.robot_mode_lock.check_setup(self.robot_setup, self.robot_setup_revision)
        if commands.request_id in self.dispatched_requests or self.exported_commands.get(commands.request_id) != canonical_commands(commands):
            raise ValueError("execution_not_exported_by_session")
        contract = ControlSkillContract.model_validate(skill_contract)
        contract.validate_commands(commands)
        profile = self.robot_profiles.resolve(RobotSetupRequest(mode="dual", profile_id=self.robot_setup.profile_id))
        profile.validate_scene(self.require_scene(), self.robot_setup)
        return ExecutionEnvelopeV41(boundary_version="brain.execution.v41.proposal.1",
            session_id=session_id, commands=commands, scene=self.require_scene(), setup=self.robot_setup,
            setup_revision=self.robot_setup_revision, skill_contract_revision=contract.revision,
            runtime=self.arm_states)

    def mark_dispatched(self, commands):
        if commands.schema_version == "3.0":
            raise ValueError("unsupported_protocol_version: staged_dual_v3_retired")
        # Replay support is not execution capability. Until the live adapter
        # negotiates v4 and supplies its result contract, never dispatch this
        # graph through either the flat v2 or staged v3 controller path.
        if commands.schema_version in {"4.0", "4.1"}:
            raise ValueError("unsupported_protocol_version: dual_arm_sequence_live_adapter_unavailable")
        if self.pending_execution_request is not None:
            raise ValueError("execution_pending")
        if self.sync_state != "synchronized" or self.session_action in {"pause", "close"}:
            raise ValueError("session_not_ready_for_dispatch")
        scene = self.require_scene()
        if self.robot_setup is not None and self.robot_setup.mode == "dual":
            raise ValueError("execution_commands_version_mismatch")
        if (commands.scene_id, commands.scene_version) != (scene.scene_id, scene.scene_version):
            raise ValueError("execution_scene_mismatch")
        payload = canonical_commands(commands)
        if commands.request_id in self.dispatched_requests or self.exported_commands.get(commands.request_id) != payload:
            raise ValueError("execution_not_exported_by_session")
        self.pending_commands = payload
        self.pending_execution_request = commands.request_id
        self.dispatched_requests.add(commands.request_id)

    def apply_execution_feedback(self, feedback: ExecutionFeedback, *, confirmed_scene=None, feedback_source="external", execution_checkpoint=None, holding_by_arm=None):
        if self.pending_commands and self.pending_commands["schema_version"] == "3.0":
            from ..contracts.feedback_v3 import ExecutionFeedbackV3
            if not isinstance(feedback, ExecutionFeedbackV3):
                raise ValueError("execution_feedback_version_mismatch")
            return self._apply_dual_feedback(feedback, confirmed_scene=confirmed_scene, feedback_source=feedback_source)
        feedback = ExecutionFeedback.model_validate(feedback.model_dump())
        if self.pending_execution_request != feedback.request_id:
            raise ValueError("execution_feedback_stale_or_unknown_request")
        expected = {c["command_id"] for c in self.pending_commands["commands"]}
        actual = [c.command_id for c in feedback.commands]
        if len(actual) != len(set(actual)) or not set(actual) <= expected:
            raise ValueError("execution_feedback_command_mismatch")
        if feedback.status == "success" and (set(actual) != expected or any(c.status != "success" for c in feedback.commands)):
            raise ValueError("execution_feedback_incomplete_success")
        scene = self.require_scene()
        if feedback.holding_object is not None and feedback.holding_object not in {o.object_id_in_scene for o in scene.objects}:
            raise ValueError("execution_feedback_holding_unknown")
        candidate = None
        if confirmed_scene is not None:
            candidate = self._confirmed_scene_view(confirmed_scene)
            if candidate.scene_id != scene.scene_id or candidate.scene_version <= scene.scene_version:
                raise ValueError("execution_feedback_scene_mismatch")
            if feedback.holding_object is not None and feedback.holding_object not in {o.object_id_in_scene for o in candidate.objects}:
                raise ValueError("execution_feedback_holding_unknown")
        if feedback_source not in {"external", "simulated"}:
            raise ValueError("execution_feedback_source_invalid")
        from .execution_checkpoint import bind
        checkpoint = (bind(execution_checkpoint, candidate, feedback.request_id, feedback.holding_object, holding_by_arm)
                      if candidate is not None else None)
        self.sync_state = "unknown"
        if candidate is not None:
            manager = self._candidate_manager(candidate)
            self._check_snapshot(self.platform.load_scene(candidate), candidate)
            self._commit_manager(manager)
            self.sync_state = "synchronized"
        if candidate is not None:
            self.execution_checkpoint = checkpoint
            self.holding_by_arm = dict(holding_by_arm or {})
        self.holding_object = feedback.holding_object
        if self.robot_setup is not None and self.robot_setup.mode == "single":
            from ..contracts.robot_setup import RobotRuntimeState
            self.arm_states = RobotRuntimeState(arms={"single": {"state_known": candidate is not None,
                                                                  "holding_object": feedback.holding_object}})
        self.last_feedback_source = feedback_source
        self.pending_execution_request = None
        self.pending_commands = None
        return feedback.status

    def _validate_execution_scene(self, candidate, *, kind):
        """Validate authoritative snapshots identically before any platform I/O."""
        from ..contracts.robot_setup import RobotSetupRequest
        scene = self.require_scene()
        if candidate.scene_id != scene.scene_id or candidate.scene_version <= scene.scene_version:
            raise ValueError(f"execution_{kind}_scene_mismatch")
        if {o.object_id_in_scene for o in candidate.objects} != {o.object_id_in_scene for o in scene.objects}:
            raise ValueError(f"execution_{kind}_object_set_changed")
        if self.robot_profiles is None or self.robot_setup is None:
            raise ValueError("robot_setup_profile_not_registered")
        profile = self.robot_profiles.resolve(RobotSetupRequest(mode=self.robot_setup.mode,
            profile_id=self.robot_setup.profile_id))
        profile.validate_scene(candidate, self.robot_setup)
        from ..scene.component_access import SceneIndex
        actual, template = SceneIndex(candidate), SceneIndex(profile.template)
        for side, arm in self.robot_setup.arms.items():
            expected_id = profile.setup.arms[side].robot_object_id
            if actual.robot_driver(arm.robot_object_id).deployment_configuration() != template.robot_driver(expected_id).deployment_configuration():
                raise ValueError("robot_profile_driver_configuration_mismatch")
        self.reference_registry.validate_scene(candidate)

    def _apply_dual_feedback(self, feedback, *, confirmed_scene=None, feedback_source="external"):
        from ..contracts.commands import parse_commands
        from ..contracts.feedback_v3 import ExecutionFeedbackV3
        from ..contracts.robot_setup import RobotRuntimeState, ArmRuntimeState
        feedback = ExecutionFeedbackV3.model_validate(feedback.model_dump())
        if self.pending_execution_request != feedback.request_id:
            raise ValueError("execution_feedback_stale_or_unknown_request")
        plan = parse_commands(self.pending_commands)
        feedback.validate_against(plan, self.arm_states)
        if plan.robot_setup != self.robot_setup or plan.robot_setup_revision != self.robot_setup_revision:
            raise ValueError("execution_robot_setup_mismatch")
        if feedback_source not in {"external", "simulated"}:
            raise ValueError("execution_feedback_source_invalid")
        scene = self.require_scene()
        candidate = self._confirmed_scene_view(confirmed_scene) if confirmed_scene is not None else None
        if candidate is not None:
            self._validate_execution_scene(candidate, kind="feedback")
        known = {o.object_id_in_scene for o in (candidate or scene).objects}
        if any(a.holding_object is not None and a.holding_object not in known for a in feedback.arms.values()):
            raise ValueError("execution_feedback_holding_unknown")
        if not {a.robot_object_id for a in self.robot_setup.arms.values()} <= known:
            raise ValueError("execution_feedback_robot_missing")
        # Preserve measured partial results even if subsequent scene sync fails.
        # Missing arm feedback is unknown, never copied from its peer or rolled
        # back to the pre-execution empty state.
        self.arm_states = RobotRuntimeState(arms={side: feedback.arms.get(side, ArmRuntimeState(state_known=False))
                                                  for side in ("left", "right")})
        self.sync_state = "unknown"
        self.last_feedback_source = feedback_source
        from ..contracts.feedback_v3 import ExecutionRecoveryContext
        self.recovery_context = ExecutionRecoveryContext(request_id=feedback.request_id, scene_id=scene.scene_id,
            base_scene_version=scene.scene_version, minimum_scene_version=candidate.scene_version if candidate else scene.scene_version + 1,
            robot_setup_revision=self.robot_setup_revision, feedback_status=feedback.status, source=feedback_source)
        self.pending_execution_request = None
        self.pending_commands = None
        if candidate is not None:
            manager = self._candidate_manager(candidate)
            self._check_snapshot(self.platform.load_scene(candidate), candidate)
            self._commit_manager(manager)
            self.sync_state = "synchronized"
            self.recovery_context = None
        return feedback.status
