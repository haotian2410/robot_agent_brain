"""Loopback-only persistent Agent service. Supervised task queue."""
from ..session.brain_session import BrainSession
import asyncio
from ..perf_trace import timed, trace_scope, current_trace, stamp, span
import hashlib
import json
import threading
import time
from concurrent.futures import wait
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from aiohttp import web
from ..adapters.ols_index import editor_scene_file
from ..application import BrainApplication
from ..config import BrainConfig
from ..contracts.scene import parse_scene_document
from ..scene.component_access import SceneIndex
from ..scene.component_reference_registry import ComponentReferenceRegistry
from .assets import acknowledge_catalog_headers, check_ols
from .gateway import GatewayScenePlatformAdapter, durable_json
from .protocol import PROTOCOL_VERSION, StartTask, SessionRequest, digest, loopback_url, validate_web_scene
from .task_store import TaskStore
from .supervisor import BoundedProbes, Supervisor, progress_text
from . import recovery, replies
from ..reliability import advance, current as current_attempt


def task_artifact_is_scoped(path, session_root, result):
    """Allow this task's persisted child artifacts, never sibling task data."""
    import re
    root = Path(session_root).resolve()
    ids = [result.get("request_id")]
    ids.extend(s.get("request_id") for s in (result.get("metrics") or {}).get("steps", []))
    for identifier in ids:
        if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
            continue
        allowed = (root / identifier).resolve()
        if allowed.is_relative_to(root) and Path(path).resolve().is_relative_to(allowed):
            return True
    return False


class _RecoveryReply(RuntimeError):
    def __init__(self, result):
        super().__init__("failure_context_reply")
        self.result = result


def _read_only_identity(session, request, *, verify_initial=False, verify_live=False):
    """Identify a read-only reply only against an unchanged, confirmed world."""
    world = session.scene
    platform = getattr(session, "platform", None)
    if (getattr(session, "sync_state", None) != "synchronized"
            or getattr(session, "pending_execution_request", None)
            or getattr(platform, "lease_uncertain", False)
            or getattr(platform, "lease_state", None) == "unknown"):
        return {}
    if verify_live or (world is None and verify_initial):
        # A first-turn clarification can precede ownership of a preset.
        # In camera mode the session may still hold a previous quick task's scene.
        # Require the live browser's independent confirmation. Do not
        # accept the preset, advance the allocator or acquire a lease.
        if (not getattr(request, "browserID", None)
                or getattr(platform, "browser_id", None) != request.browserID
                or getattr(platform, "session_id", None) != request.sessionID
                or getattr(platform, "lease", None)):
            return {}
        try:
            # Optional reply metadata must not wait out a planning-sized timeout.
            budget = {"timeout": 2.0} if verify_live else {}
            world = platform.read_live(lease_snapshot=False, remember_allocator=False, **budget)
        except (httpx.HTTPError, ValueError):
            return {}
    if world is None or digest(world) != request.sceneDigest:
        return {}
    return dict(scene_id=world.scene_id, scene_version=world.scene_version,
                scene_sub_version=world.scene_sub_version, sceneDigest=request.sceneDigest,
                commitReceipts=[])


def _checkpoint_v3_turn(app, session, session_id, task_id):
    """Fence every child checkpoint until its outer conversation turn lands."""
    if getattr(session, "pending_conversation_turn_id", None) or session.pending_step_ledger:
        raise ValueError("conversation_recovery_pending_ledger")
    session.pending_conversation_turn_id = f"web-{task_id}"
    try:
        app._save_session(session_id)
    except Exception as exc:
        # No child was allowed to start.
        session.pending_conversation_turn_id = None
        raise ValueError("checkpoint_write_failed: 会话检查点保存失败，本次指令未执行。") from exc


def _interrupted_v3_reply(session, request):
    """A synchronized scene is evidence of its current state only, never of intent."""
    from .goal_input import _english, _question
    platform = getattr(session, "platform", None)
    identity = _read_only_identity(session, request, verify_initial=True)
    if (not identity or getattr(session, "execution_reconciliation", None)
            or getattr(session, "recovery_context", None)
            or getattr(platform, "lease", None)
            or getattr(platform, "lease_state", None) in {"granted", "quarantine"}):
        message = ("Check the current scene and execution state before continuing." if _english(request)
                   else "上一轮的对话记录未完成，请先核验当前场景和执行状态。")
        return dict(outcome="failed", executed=False, reply=message,
                    error=dict(code="conversation_recovery_pending_ledger", message=message))
    message = ("The previous turn was interrupted. This request was not executed. "
               "Check the scene and restate only the remaining work." if _english(request)
               else "上一轮的对话记录未完成，本次指令未执行。请先核对场景，再完整说明仍需执行的操作。")
    return {**identity, **_question("conversation_checkpoint_interrupted", message)}


def _retire_interrupted_work(memory, turn):
    """Withdraw the stale proposal without issuing a receipt for either request."""
    from ..session.conversation_memory import FailureChainState
    from ..session.fusion_memory import GoalMemory, Revision
    active = memory.unresolved_chain
    if active is not None:
        active.state = FailureChainState.CANCELLED
        active.latest_question = None
    if memory.manifest is not None:
        memory.manifest.cancel(turn.turn_id, turn.raw_user_text, memory.pending_context)
    memory.pending_context.clear()
    old = memory.goals
    # This diagnostic is not fresh evidence of the gripper, poses or effects.
    revision = Revision(turn=turn.turn_id, intent="cancel", utterance=turn.raw_user_text,
                        before=old.current_goal, after="")
    memory.goals = GoalMemory(lifecycle="cancelled", confirmed=old.confirmed,
                              goal_id=old.goal_id or turn.turn_id, original_goal=old.original_goal,
                              revisions=[*old.revisions[-31:], revision])
    memory.upsert_turn(turn)


# Debug evidence is intentionally a bundle, not a caller-selected filesystem
# path.  Keeping the allow-list here makes the HTTP endpoint safe even when a
# provider writes arbitrary text into its raw response.
_UNSUPPORTED_CAPABILITIES = frozenset({
    "web_platform_profile_unsupported", "capability_unsupported", "robot_profile_not_registered",
    "robot_setup_profile_not_registered", "dual_planner_capability_unsupported",
    "dual_recipe_capability_unsupported", "control_dual_arm_not_ready",
    "placement_offset_final_object_anchor_unsupported", "atomic_capability_unsupported",
})

_DEBUG_FILES = {
    "brain_turn.json", "task_intent.json", "grounded_task.json", "skill_plan.json",
    "model_calls.json", "semantic_protocol.json", "raw_model_response.json", "raw_model_response.txt",
    "traceback.txt", "planner_context.json", "planner_skill_catalog.json",
    "raw_skill_plan.json", "normalized_skill_plan.json", "skill_plan_validation.json",
}


def failure_detail(reason, code, fallback="控制端未报告成功"):
    """Quote the control's evidence sentence exactly once, keeping the code readable.

    ``error_messages`` already renders 「中文句（CODE）」, so appending the code again
    would print it twice inside one sentence the user has to read.
    """
    text = (reason or "").strip()
    if not text:
        return code or fallback
    return text if not code or code in text else f"{text}（{code}）"


class AgentService:
    # §5.3 keeps this reading inside the Gateway's three seconds, but an OLS catalog check walks every
    # model, robot and scene (~55 reads plus a digest each).  The verdict changes when the library
    # changes, not every five seconds, so a health reading reuses the last one for a while.
    ASSET_CHECK_TTL_SECONDS = 30.0

    def __init__(self, config, *, gateway_url="http://127.0.0.1:8099", ols_url="http://127.0.0.1:8000",
                 joint_inventory=None, camera_id=5, provider=None, platform_factory=None, control_skill_contract=None, visual_hand_feedback=None, worker_store=False):
        self.visual_hand_feedback=visual_hand_feedback
        from ..world.service import configure
        self.worlds = configure(config)
        if config.scene_id_bits != 32:
            raise ValueError("web_uint32_configuration_required")
        loopback_url(config.base_url)
        self.gateway_url, self.ols_url = loopback_url(gateway_url), loopback_url(ols_url)
        self.config, self.camera_id = config, camera_id
        self.output = Path(config.output_dir).resolve()
        self.joints = json.loads(Path(joint_inventory).read_text(encoding="utf-8")) if joint_inventory else None
        if config.asset_library_root and self.joints is None:
            raise ValueError("robot_joint_inventory_required")
        self.references = ComponentReferenceRegistry(config.component_reference_rules)
        self.tasks = TaskStore(self.output / "agent_tasks.sqlite3", worker=worker_store)
        spec = None
        if not worker_store and provider is None and platform_factory is None and visual_hand_feedback is None:
            spec = dict(config=config, gateway_url=gateway_url, ols_url=ols_url, joint_inventory=joint_inventory,
                        camera_id=camera_id, control_skill_contract=control_skill_contract)
        self.supervisor = Supervisor(self, spec)
        self.camera_bindings = {}
        self.binding = None
        self.platform_override = platform_factory
        self.app = BrainApplication(config, provider=provider, platform_factory=self.platform, control_skill_contract=control_skill_contract)
        template = self.app.bootstrapper.template_scene
        if template is not None:
            # OLS uses this title for display. WebEditor's scene model only
            # round-trips scene_name, so omit the localized title when deriving
            # a browser scene from the template. Keep the OLS file intact.
            document = template.raw_document()
            title_fields = {"scene_name_Chinese", "scene_name_zh-CN", "scene_name_en-US"} & document.keys()
            if title_fields:
                for key in title_fields:
                    del document[key]
                self.app.bootstrapper.template_scene = parse_scene_document(document).view
        self.semantic_planner = None
        if getattr(config, "semantic_bundle", None) and (worker_store or spec is None):
            try:
                from ..semantic_planning.engine import Engine
                self.semantic_planner = Engine(self.app)
            except Exception as exc:  # noqa: BLE001 - Optional third-party NLP initialization can fail without disabling the main planner.
                # A missing optional grammar or head must not strand an entire
                # worker pool. The unchanged full planner retains its own guards.
                replies.diagnose(self.output, "startup", "semantic_init", exc)
                import logging
                logging.getLogger(__name__).warning(
                    "Semantic initialization unavailable (%s); using full planner", type(exc).__name__)
        self.queue = asyncio.Queue()
        self.perf_pending = {}
        self.task_timing = {}
        self.mutex = asyncio.Lock()
        self.worker = None
        self.execution_port = None
        # A dispatch freezes the browser for as long as the simulator runs, so the
        # only useful answer to "what is it doing" is the command it is on.
        self.progress = {}
        self.last_health = {}
        self.probes = BoundedProbes()
        self.assets_check = None
        self.assets_refreshing = False
        self.assets_lock = threading.Lock()
        # A fresh httpx.Client costs about 0.3 s here (certificate loading), and the legs build them
        # concurrently on every reading -- which is how a ready service overran the Gateway's three
        # seconds and read as unreachable.  One shared client keeps /health in milliseconds.
        self.probe_client = httpx.Client(timeout=httpx.Timeout(1.0, connect=0.5), trust_env=False)
        # The catalog walk runs on its own thread, so it must not sit in the same connection pool as
        # the three legs a health reading waits on -- ~55 queued reads there otherwise stretch a
        # concurrent /health past the Gateway's three seconds, which is the very form §5.3 forbids.
        # OLS hashes asset contents when listing versions. Allow the background
        # catalog read the same 10 s as task-time verification on large libraries.
        self.catalog_hooks = ({"response": [acknowledge_catalog_headers]}
                              if getattr(self.app.provider, "fusion_router", None) else {})
        self.catalog_client = httpx.Client(timeout=httpx.Timeout(1.0, connect=0.5, read=10.0),
                                           event_hooks=self.catalog_hooks, trust_env=False)

    def platform(self):
        if self.binding is None:
            raise ValueError("session_binding_required")
        if self.platform_override:
            return self.platform_override(self.binding)
        return GatewayScenePlatformAdapter(self.gateway_url, self.binding["browser"],
            read_timeout=70 if getattr(getattr(self.app, "provider", None), "fusion_router", None) else 20,
            camera_id=self.camera_bindings.get(self.binding["id"], self.camera_id),
            session_id=self.binding["id"],
            joint_inventory=self.joints, reference_registry=self.references,
            journal_dir=self.output / self.binding["id"] / "gateway_transactions")

    def execution(self):
        """The control runner, built on first use so an offline service needs no exec env.

        The asset root is the OLS data directory the browser itself reads from:
        the control side resolves every mesh path against it, so a second copy
        of the library would mean two worlds that drift apart.
        """
        if not self.config.execution_enabled:
            # The configuration is the only execution authorization, so a runner
            # fitted onto a service that forbids dispatching stays unused.
            return None
        if self.execution_port is None:
            from ..adapters.subprocess_execution import SubprocessExecutionAdapter
            if not self.config.asset_library_root:
                raise ValueError("execution_asset_root_required")
            self.execution_port = SubprocessExecutionAdapter(
                python=self.config.execution_python, control_root=self.config.execution_control_root,
                library=self.config.execution_library, link_root=self.config.execution_link_root,
                asset_root=self.config.asset_library_root, object_library_url=self.ols_url,
                workspace_root=self.config.execution_workspace_root or str(self.output / "executions"),
                timeout_seconds=self.config.execution_timeout_seconds,
                collision_model=self.config.execution_collision_model,
                # Perception is the same model the Brain plans with: the control
                # side would otherwise reach for its own, unusable cloud key.
                vlm_base_url=self.config.base_url, vlm_model=self.config.model)
        return self.execution_port

    @timed("web.session.bind", component="brain.web")
    def _bind(self, session_id):
        self.binding = self.tasks.binding(session_id)
        session = self.app.get_session(session_id)
        if (session.platform.browser_id != self.binding["browser"]
                or getattr(session.platform, "session_id", None) != self.binding["id"]):
            session.platform = self.platform()
        return session

    def _initial_platform(self, scene):
        template = self.app.bootstrapper.template_scene
        manifest = self.config.scene_platform_object_ids
        if template is not None and self.config.editor_scene_manifests:
            path = editor_scene_file(self.config.asset_library_root, self.config.editor_scene_manifests,
                                     scene.scene_name)
            manifest = self.config.editor_scene_manifests[path.stem]
            template = self.app.codec.load(path)
        catalog = {item["asset_key"] for item in self.app.robot_assembly.catalog()}
        if template is not None and catalog:
            actual = SceneIndex(scene)
            robot_ids = set()
            for obj in scene.objects:
                identifier = obj.object_id_in_scene
                if actual.metadata_type(identifier) != "robot":
                    continue
                ref = actual.metadata_ref(identifier)
                if not ref or "robot:" + ref.rsplit("/", 1)[-1] not in catalog:
                    raise ValueError("web_platform_profile_unsupported")
                robot_ids.add(identifier)
            expected = SceneIndex(template)
            # A new conversation imports its current OLS assembly. Preset robot
            # ids may have been retired; never protect a task prop in their place.
            manifest = {identifier for identifier in manifest or set()
                        if expected.metadata_type(identifier) != "robot"} | robot_ids
        return template, manifest

    @timed("web.scene.validate", component="brain.web")
    def validate_scene(self, scene, session=None):
        scene = validate_web_scene(scene, self.joints, self.references)
        if session is not None and session.scene is not None:
            # The protocol's empty document is only a bootstrap input for an
            # uninitialized session.  Once a session owns a scene, accepting
            # scene_id=0 here would bypass the scene identity/CAS checks and
            # let a stale browser reset the session after the real snapshot.
            if scene.scene_id == 0 and not scene.objects:
                raise ValueError("browser_scene_identity_invalid: initialized session cannot submit empty scene")
            previous = session.scene
            if scene.scene_id != previous.scene_id:
                raise ValueError("browser_new_session_required")
            old_index, new_index = SceneIndex(previous), SceneIndex(scene)
            for identifier in session.platform_object_ids or set():
                def deployment(obj):
                    value = obj.model_dump(mode="json")
                    for component in value["components"]:
                        if component["component_type"] == "RobotDriver":
                            component["properties"].pop("now_joint_positions_rad", None)
                    return value
                try:
                    unchanged = deployment(old_index.object(identifier)) == deployment(new_index.object(identifier))
                except LookupError:
                    unchanged = False
                if not unchanged:
                    raise ValueError("web_platform_profile_unsupported")
            return scene
        # A browser may intentionally start a fresh conversation on the
        # protocol's empty document.  Brain will bootstrap the configured
        # platform scene when the first command is processed.
        if scene.scene_id == 0 and not scene.objects:
            return scene
        # Importing an assembly for scene edits does not grant robot execution.
        if self.app.bootstrapper.template_scene is not None:
            template_scene, manifest = self._initial_platform(scene)
            template = SceneIndex(template_scene)
            actual = SceneIndex(scene)
            template_ids = {obj.object_id_in_scene for obj in template_scene.objects}
            for identifier in manifest or []:
                if self.app.robot_assembly.catalog() and (identifier not in template_ids or template.metadata_type(identifier) == "robot"):
                    continue
                if {c.component_type for c in actual.object(identifier).components} != {c.component_type for c in template.object(identifier).components}:
                    raise ValueError("web_platform_profile_unsupported")
                if actual.metadata_ref_properties(identifier) != template.metadata_ref_properties(identifier):
                    raise ValueError("web_platform_profile_unsupported")
                driver = template.robot_driver(identifier)
                if driver and (actual.robot_driver(identifier) is None or
                    actual.robot_driver(identifier).deployment_configuration() != driver.deployment_configuration()):
                    raise ValueError("web_platform_profile_unsupported")
        return scene

    def activate(self, request):
        # Validate the requested scene/profile before changing the active binding.
        # An invalid upload or camera request must not deactivate the current
        # conversation and strand the browser without a recoverable session.
        from .camera_policy import choose_camera
        previous_active = [item for item in self.tasks.sessions() if item["active"]]
        previous_binding = dict(self.binding) if isinstance(self.binding, dict) else self.binding
        new_session = request.sessionID is None
        existing = None
        previous_session_camera = None
        previous_platform_camera = None
        previous_platform_original_camera = None
        candidate = None
        camera_scene = None
        automatic_camera, camera_reason = None, "scene_not_available"
        try:
            # Inspect ownership before _bind(), because _bind() updates the
            # process-local platform binding.  A foreign browser must not be
            # able to alter that pointer even when activation is rejected.
            if request.sessionID is not None:
                binding = self.tasks.binding(request.sessionID)
                if binding["browser"] != request.browserID:
                    raise ValueError("session_browser_not_active")
                if binding["uncertain"]:
                    raise ValueError("session_reconciliation_required")
                existing = self._bind(request.sessionID)
                if ("prefer_auto_resolve" in request.model_fields_set
                        and getattr(existing, "prefer_auto_resolve", False) != request.prefer_auto_resolve
                        and getattr(existing, "conversation_memory", None) is not None
                        and existing.conversation_memory.active_failure_chain is not None
                        and existing.conversation_memory.active_failure_chain.state.value == "waiting_user"):
                    raise ValueError("failure_chain_policy_change_forbidden")
                previous_session_camera = getattr(existing, "camera_id", None)
                previous_platform_camera = getattr(existing.platform, "camera_id", None)
                previous_platform_original_camera = getattr(existing.platform, "original_camera_id", None)
            candidate = self.validate_scene(request.scene, existing) if request.scene is not None else None
            camera_scene = candidate if candidate is not None else (existing.scene if existing is not None else None)
            automatic_camera, camera_reason = choose_camera(camera_scene) if camera_scene is not None else (None, "scene_not_available")
            if request.camera_id is not None and camera_scene is not None:
                if SceneIndex(camera_scene).component(request.camera_id, "Camera") is None:
                    raise ValueError("camera_binding_invalid")
            if (request.camera_id is not None and existing is not None
                    and existing.camera_id is not None and existing.camera_id != request.camera_id):
                raise ValueError("camera_binding_immutable")
        except Exception:
            # No TaskStore mutation has happened yet, but _bind() may have
            # changed the service's process-local pointer.
            self.binding = previous_binding
            raise

        # Live validation still repeats in the worker; a restarted uncertain
        # binding stays blocked. TaskStore.activate performs the final CAS.
        camera_sentinel = object()
        previous_camera = self.camera_bindings.get(request.sessionID, camera_sentinel)
        try:
            identifier = self.tasks.activate(request.browserID, request.sessionID,
                                             runtime_mode=request.runtime_mode, allow_active_task=request.allowActiveTask,
                                             prefer_auto_resolve=(request.prefer_auto_resolve
                                                                  if "prefer_auto_resolve" in request.model_fields_set
                                                                  else None))
        except Exception:
            # The preflight bind is intentionally read-only from the database's
            # point of view, but it updates the process-local platform pointer.
            # Restore it when the final CAS rejects (for example task_busy), so
            # a failed switch cannot make the worker address the wrong session.
            self.binding = previous_binding
            raise
        try:
            if request.camera_id is not None:
                self.camera_bindings[identifier] = request.camera_id
            session = existing if existing is not None else self._bind(identifier)
            session.prefer_auto_resolve = bool(self.tasks.binding(identifier).get("prefer_auto_resolve", 0))
            if existing is not None and getattr(session, "platform", None) is None:
                session = self._bind(identifier)
        except Exception:
            self.binding = previous_binding
            if existing is not None:
                existing.camera_id = previous_session_camera
                existing.platform.camera_id = previous_platform_camera
                existing.platform.original_camera_id = previous_platform_original_camera
            if previous_camera is camera_sentinel:
                self.camera_bindings.pop(identifier, None)
            else:
                self.camera_bindings[identifier] = previous_camera
            self.tasks.rollback_activation(identifier, previous_active,
                                           remove_new=new_session)
            if new_session:
                # _bind() creates an in-memory BrainSession before the first
                # checkpoint.  If activation later fails, remove that cache
                # too; otherwise a future request could resurrect a deleted
                # TaskStore row from this half-created session.
                self.app.sessions.pop(identifier, None)
                self.app.revisions.pop(identifier, None)
            raise
        try:
            if candidate is None:
                camera_scene = session.scene
                automatic_camera, camera_reason = choose_camera(camera_scene) if camera_scene is not None else (None, "scene_not_available")
            if request.camera_id is None and camera_scene is not None:
                session.camera_id = automatic_camera
                self.camera_bindings[identifier] = automatic_camera
                session.platform.camera_id = automatic_camera
                session.platform.original_camera_id = automatic_camera
                self.app._save_session(identifier)
            if request.camera_id is not None:
                session.camera_id = request.camera_id
                self.app._save_session(identifier)
        except Exception:
            self.binding = previous_binding
            if existing is not None:
                existing.camera_id = previous_session_camera
                existing.platform.camera_id = previous_platform_camera
                existing.platform.original_camera_id = previous_platform_original_camera
            if previous_camera is camera_sentinel:
                self.camera_bindings.pop(identifier, None)
            else:
                self.camera_bindings[identifier] = previous_camera
            self.tasks.rollback_activation(identifier, previous_active,
                                           remove_new=new_session)
            if new_session:
                self.app.sessions.pop(identifier, None)
                self.app.revisions.pop(identifier, None)
            raise
        return {"sessionID":identifier,"browserID":request.browserID,
                **self.runtime_info(identifier),
                "camera_id":getattr(session, "camera_id", None),
                "camera_selection_reason":camera_reason if request.camera_id is None else "explicit_configuration",
                "session_phase":getattr(session, "session_phase", "setup"),"active":True, **self.mode_state(session)}

    def runtime_info(self, session_id=None):
        mode = self.tasks.binding(session_id)["runtime_mode"] if session_id else "sim_truth"
        return dict(runtime_mode=mode, execution_enabled=bool(
            mode == "sim_truth" and self.config.execution_enabled), operation_only=mode != "sim_truth")

    def camera_preview_only(self, session_id):
        return bool(getattr(self, "worlds", None) and self.worlds.private_api
                    and self.tasks.binding(session_id)["runtime_mode"] != "sim_truth")

    @timed("web.execute", component="brain.web")
    def execute(self, identifier):
        from ..response_language import responding_in
        record = self.tasks.get(identifier)
        if current_attempt() and not self.tasks.intact(record):
            self.tasks.interrupt(identifier, "task_payload_invalid", owner=record["owner"])
            return []
        with responding_in(record["response_language"]):
            mode = self.tasks.binding(record["session"])["runtime_mode"]
            if record["payload"].get("quickCommandIds"):
                if mode not in {"sim_truth", "sim_vision"}:
                    raise ValueError("runtime_input_mismatch")
                from ..adapters.final_models_library import task_asset_validation
                with task_asset_validation():
                    return self._execute_task(identifier, record)
            if current_attempt():
                record, answer = recovery.recover(self, record, mode)
                if answer:
                    # Replies that bypass the planner also bypass its normal scene
                    # receipt. A camera cancellation must work even while offline.
                    # Only attach identity verified independently of the submitted
                    # snapshot. Never send the world to the camera model.
                    if mode in {"sim_vision", "sim_truth"}:
                        try:
                            answer.update(_read_only_identity(
                                self._bind(record["session"]),
                                StartTask.model_validate(record["payload"]),
                                verify_live=True,
                            ))
                        except Exception as exc:  # noqa: BLE001 - optional metadata cannot revoke cancellation
                            replies.diagnose(self.output, identifier, "reply_identity", exc)
                    state = "等待澄清" if answer["outcome"] == "clarification_required" else "任务完成"
                    self.tasks.update(identifier, state, replies.render(answer, record["response_language"]))
                    return []
            from contextlib import nullcontext
            adapter = getattr(self, "semantic_planner", None)
            scope = nullcontext()
            if adapter:
                from ..semantic_planning.frame import request_scope
                scope = request_scope(adapter, self, record, mode)
            with scope:
                return self._plan_request(identifier, record, mode)

    def _plan_request(self, identifier, record, mode):
        if mode != "sim_truth":
            from ..v4.runtime import visual_task
            return visual_task(self, record, mode)
        if getattr(getattr(self.app, "provider", None), "fusion_router", None) is not None:
            from contextlib import nullcontext
            from ..adapters.final_models_library import task_asset_validation
            scope = getattr(self.app.provider, "web_task", None)
            with task_asset_validation(), (scope(identifier) if scope else nullcontext()):
                return self._execute_task(identifier, record)
        return self._execute_task(identifier, record)

    def _execute_task(self, identifier, record):
        started = time.perf_counter()
        timing = self.task_timing.setdefault(identifier, {})
        timing["_started"] = started
        queued = timing.pop("enqueued", None)
        if queued is not None:
            timing["queue_s"] = started - queued
        request = StartTask.model_validate({**record["payload"], "language":record["response_language"]})
        if request.change_kind == "platform_rebind":
            self.config.release_policy.deny_dynamic_platform()
        self.tasks.update(identifier, "进行中")
        session = None
        platform = None
        result = None
        trajs = []
        uncertain = False
        scene_before_digest = None
        decomposition_pages = []
        raw_user_command = record.get("original_command", request.command)
        try:
            session = self._bind(request.sessionID)
            if getattr(getattr(self.app, "provider", None), "fusion_router", None) is not None:
                session.fusion_context = {"predictions": []}
            scene_before_digest = digest(session.scene) if session.scene is not None else None
            if request.quickCommandIds:
                from .quick_tasks import read_preset
                preset = read_preset(self.config.asset_library_root, request)
                raw_user_command = preset.label
                request = request.model_copy(update={'command': preset.label})
                recovered = None
            else:
                recovered = self._maybe_recover(session, request)
            if isinstance(recovered, dict):
                # A pre-lease clarification never enters _run_step, which
                # normally supplies this evidence for an uninitialized view.
                if (session.scene is None and recovered.get("outcome") == "clarification_required"
                        and isinstance(request.scene, dict) and request.scene.get("scene_id") == 0
                        and request.scene.get("objects") == []):
                    recovered.setdefault("camera_selection_reason", "no_scene")
                if (getattr(self.config, "context_mode", "v2") in {"v3", "v3.1"}
                        and getattr(session, "fusion_context", {}).get("intent") == "cancel"):
                    # Cancel has no lease or child. Fence the first save in
                    # finally until the old goal can no longer supply a plan.
                    session.pending_conversation_turn_id = f"web-{identifier}"
                raise _RecoveryReply(recovered)
            if recovered is not None:
                request.command = recovered
            if request.sessionID in self.camera_bindings:
                session.camera_id = self.camera_bindings[request.sessionID]
            platform = session.platform
            scene = self.validate_scene(request.scene, session)
            from .camera_policy import choose_camera
            session.camera_id, _ = choose_camera(scene)
            platform.camera_id = session.camera_id
            if session.original_scene_manifest is None:
                platform.original_camera_id = session.camera_id
            platform.receipts = []
            platform.write_attempted = False
            platform.last_transaction = None
            platform.lease_state = "not_requested"
            platform.lease_uncertain = False
            platform.capabilities()
            if self.config.asset_library_root:
                with httpx.Client(timeout=10, trust_env=False, event_hooks=self.catalog_hooks) as client:
                    check_started = time.perf_counter()
                    check_ols(client, self.ols_url, self.config.asset_library_root)
                    timing["ols_check_s"] = time.perf_counter() - check_started
            lease_started = time.perf_counter()
            advance("lease", effect="lease")
            platform.acquire_lease(identifier, scene)
            advance("planning")
            timing["acquire_lease_s"] = time.perf_counter() - lease_started
            cd = getattr(session, "fusion_context", {}).get("cd")
            if cd is not None:
                cd.verify(session, scene)
            if scene.objects:
                manifest = session.platform_object_ids if session.scene is not None else self._initial_platform(scene)[1]
                self.app.accept_browser_scene(request.sessionID, scene, platform_object_ids=manifest,
                                               change_kind=request.change_kind)
            # An empty browser document has no platform manifest to accept.  The application
            # bootstrap path below owns creation of the initial scene and will publish it through
            # the same lease; accepting it here would incorrectly require table/robot ids.
            session.session_phase = "agent_owned"
            # Trusted, process-local owner context.  This is populated only
            # after the TaskStore row, browser binding and Gateway lease have
            # all been validated; model output cannot manufacture it.
            session.active_task_owner = identifier
            session.active_task_browser = request.browserID
            if cd is not None and getattr(self.config, "context_mode", "v2") in {"v3", "v3.1"}:
                # Save before activation can supersede the old proposal and
                # before any single or composite child can publish an effect.
                _checkpoint_v3_turn(self.app, session, request.sessionID, identifier)
            try:
                steps = None if request.quickCommandIds else self.decomposition(request, session)
            finally:
                ctx = getattr(session, "fusion_context", {})
                if not request.quickCommandIds and request.change_kind == "scene_edit" and (not ctx.get("amended_turn") or ctx.get("deferred_split")):
                    decomposition_pages = getattr(session.pipeline.understanding, "last_decomposition_pages", [])

            fusion = getattr(getattr(self.app, "provider", None), "fusion_router", None) is not None
            if request.quickCommandIds:
                from .quick_tasks import export_preset
                exported = export_preset(self, session, request, preset)
                report, result, trajs = self._run_step(session, platform, request, identifier,
                    request.command, expected_turn_kind="robot_task", exported=exported)
                result["quickCommandIds"] = request.quickCommandIds
                result["execution_enabled"] = bool(
                    self.config.execution_enabled and not self.camera_preview_only(request.sessionID))
            elif steps is None:
                report, result, trajs = self._run_step(session, platform, request, identifier, request.command)
            elif fusion and len(steps) == 1 and not (cd and cd.prefix):
                prepared = cd.start(session, 1) if cd else session.fusion_context.get("amended_turn")
                prepared = session.fusion_context.get("direct_turn", prepared)
                report, result, trajs = self._run_step(session, platform, request, identifier,
                    request.command, expected_turn_kind=steps[0].kind.value,
                    prepared_turn=prepared)
            else:
                prepared, evidence = (None, None) if fusion else self._prepare_scene_robot_composite(request, session, steps)
                result, trajs = self._run_steps(session, platform, request, identifier, steps,
                                               prepared_turns=prepared, understanding_evidence=evidence)
            uncertain = session.sync_state == "unknown"
        except Exception as exc:
            failure_details = {"diagnostic_id": f"task-{identifier}"}
            uncertain = (session is not None and session.sync_state == "unknown") or (platform is not None and platform.lease_uncertain)
            if isinstance(exc, _RecoveryReply):
                result = exc.result
                # A clarification from D or the route decision is as read-only
                # as one from memory. Both must identify the same browser frame.
                if getattr(session, "fusion_context", None) is not None:
                    result = {**result, **_read_only_identity(session, request, verify_initial=bool(
                                  session.fusion_context.get("cd_requested"))),
                              "taskID": identifier, "sessionID": request.sessionID}
                code = (result.get("error") or {}).get("code")
            else:
                replies.diagnose(getattr(self, "output", None), identifier, "execute", exc)
                message = str(exc)
                code = getattr(exc, "code", None) or replies.machine_code(message.split(":", 1)[0])
            if isinstance(exc, httpx.HTTPError):
                if isinstance(exc, httpx.HTTPStatusError):
                    failure_details["http_status"] = exc.response.status_code
                    try:
                        upstream = exc.response.json()
                        upstream_code = upstream.get("error") if isinstance(upstream, dict) else None
                        if isinstance(upstream_code, dict):
                            upstream_code = upstream_code.get("code")
                        if isinstance(upstream_code, str) and len(upstream_code) < 128 and all(
                                ch.isascii() and (ch.isalnum() or ch == "_") for ch in upstream_code):
                            failure_details["gateway_error_code"] = upstream_code
                    except ValueError:
                        pass
                if platform is not None and platform.lease_state == "not_granted":
                    code, message = "gateway_lease_not_granted", "场景服务明确未授予租约，本轮未执行；请检查浏览器连接及会话场景同步状态。"
                else:
                    code, message = "gateway_transport_error", "与场景服务通信失败；请检查连接。若会话显示待恢复，请先核验恢复证据。"
                try:
                    # Preserve the historical diagnostic field without ever
                    # copying arbitrary gateway text or headers to the UI.
                    diagnostic = {"taskID": identifier, "error": type(exc).__name__, **failure_details}
                    if isinstance(exc, httpx.HTTPStatusError):
                        diagnostic["response_body"] = json.dumps(
                            {"error": failure_details.get("gateway_error_code", "unverified_response")})
                    durable_json(self.output / request.sessionID / "web_failures" / f"{identifier}.json",
                                 diagnostic)
                except Exception as log_error:
                    replies.diagnose(getattr(self, "output", None), identifier, "failure_log", log_error)
            if not isinstance(exc, _RecoveryReply):
                result = {"taskID":identifier,"sessionID":request.sessionID,"outcome":"failed", "executed":False,
                    "reply":message,
                    "error":{"code":code,"message":message,"details":failure_details}}
                if platform is None and session is not None:
                    if request.quickCommandIds and code.startswith("quick_"):
                        # The local preset failed before a lease. Attach the browser
                        # identity only if the submitted world is still current.
                        result.update(_read_only_identity(session, request, verify_initial=True))
                    elif getattr(session, "fusion_context", {}).get("cd_requested"):
                        result.update(_read_only_identity(session, request))
        finally:
            if platform is not None:
                uncertain = uncertain or bool(getattr(platform, "lease_uncertain", False))
                result = {**(result or {}), "recovery_context": {
                    "lease_state": getattr(platform, "lease_state", "unknown"),
                    "write_attempted": getattr(platform, "write_attempted", None),
                    "transactionID": getattr(platform, "last_transaction", None)}}
                # A controller startup/dispatch failure can leave the planner without
                # an execution envelope, but it cannot make the browser scene
                # uncertain when no scene write was attempted.  In that case the
                # lease is an ordinary task lease and must be released normally;
                # quarantining it makes the next, independent session impossible.
                # Keep the reconciliation fence for any attempted/unknown write.
                if (uncertain
                        and session is not None and session.sync_state != "unknown"
                        and session.pending_execution_request is None
                        and getattr(platform, "write_attempted", None) is False
                        and getattr(platform, "last_transaction", None) is None
                        and getattr(platform, "lease_state", None) == "granted"
                        and isinstance(result, dict)
                        and result.get("outcome") == "failed"):
                    uncertain = False
                    if session is not None and session.sync_state == "unknown":
                        session.sync_state = "synchronized"
            if platform is not None:
                try:
                    platform.release_lease(uncertain=uncertain)
                    if not uncertain and platform.lease_state in {"released", "not_granted", "not_requested"}:
                        advance("saving", effect="released")
                except Exception:
                    uncertain = True
                    result = {**(result or {}), "outcome":"failed", "executed":False,
                              "reply":"浏览器编辑锁状态待确认，请勿继续修改场景。",
                              "error":{"code":"gateway_unlock_unconfirmed", "message":"Browser edit lock requires explicit recovery"}}
            if session is not None:
                session.active_task_owner = None
                session.active_task_browser = None
                if uncertain:
                    session.sync_state = "unknown"
                else:
                    # A task owns the browser only while it is being processed.  The lease
                    # release above is the authoritative end of that ownership, including
                    # semantic failures (grounding, clarification and unsupported tasks).  Keep
                    # the session editable after a confirmed release; otherwise one failed task
                    # leaves the WebEditor permanently in agent_owned and every later scene
                    # switch is rejected until a manual restart.
                    session.session_phase = "setup"
                try:
                    self.app._save_session(request.sessionID)
                except Exception as exc:
                    replies.diagnose(getattr(self, "output", None), identifier, "checkpoint", exc)
                    uncertain = bool(uncertain or getattr(platform, "write_attempted", False)
                                     or getattr(session, "pending_execution_request", None)
                                     or (result or {}).get("executed"))
                    if (result or {}).get("commitReceipts") or (result or {}).get("executed"):
                        result.setdefault("metrics", {})["memory_warning"] = {
                            "code": "checkpoint_write_failed", "diagnostic_id": f"task-{identifier}"}
                    else:
                        result = {**(result or {}),"outcome":"failed","executed":False,
                                  "reply":"会话保存失败，请先核对进度。",
                                  "error":{"code":"checkpoint_write_failed","message":str(exc)}}
        # The state word is the panel's headline, so it has to name what landed.
        # Reading everything that was not "failed" as 任务完成 called a refused
        # capability and an unanswered clarification both successes on an empty stage.
        if result is None:
            result = {"outcome": "failed", "executed": False,
                      "error": {"code": "task_result_missing", "message": "Task produced no result"}}
        if current_attempt():
            if getattr(session, "fusion_context", {}).get("intent") == "cancel":
                result["intent"] = "cancel"
            result = recovery.prepare_result(self.tasks, record, result, uncertain)
            self.tasks.stage_result(identifier, result, uncertain=uncertain)
        timing.pop("_started", None)
        timing["agent_through_release_s"] = time.perf_counter() - started
        result.setdefault("metrics", {})["task_timing"] = timing
        provider = getattr(self.app, "provider", None)
        if getattr(provider, "fusion_task_id", None) == identifier:
            from .model_trace import task_metrics
            result["metrics"].update(task_metrics(provider.calls))
        if decomposition_pages:
            result.setdefault("metrics", {})["decomposition_pages"] = decomposition_pages
        repair = getattr(session, "fusion_context", {})
        if repair.get("direct_router"):
            result["metrics"]["direct_router"] = repair["direct_router"]
        if repair.get("cd"):
            result["metrics"]["context_decomposition"] = repair["cd"].trace()
        if repair.get("cd_requested") and getattr(provider, "last_decomposition_pages", None):
            result["metrics"]["decomposition_pages"] = provider.last_decomposition_pages
        if repair.get("amended_turn"):
            result["metrics"]["semantic_reuse"] = {
                "step": repair["repaired_step"], **repair["amendment_scope"],
                "route": repair["amended_turn"].turn_kind.value}
        result.setdefault("taskID", identifier)
        result.setdefault("sessionID", request.sessionID)
        delivered = {"scene_updated", "answered", "plan_ready", "robot_configured"}
        outcome = result.get("outcome")
        state = ("任务完成" if outcome in delivered
                 else "等待澄清" if outcome == "clarification_required" else "任务失败")
        from ..response_language import localize_public
        if not current_attempt() or outcome not in {"failed", "clarification_required"} and not uncertain:
            localize_public(result, request.language)
        conversation = self._record_conversation_turn(
            request, identifier, result, scene_before_digest, uncertain,
            raw_user_command=raw_user_command)
        if conversation is not None:
            result["conversation"] = conversation
        elif getattr(self.config, "context_mode", "v2") in {"v3", "v3.1"}:
            # The action may already be committed. Report persistence
            # separately so a client never retries an action to save a note.
            result.setdefault("metrics", {}).setdefault("memory_warning", {
                "code": "conversation_memory_write_failed", "diagnostic_id": f"task-{identifier}"})
        from ..semantic_context import ACTIVE
        semantic_options = {}
        if (frame := ACTIVE.get()) is not None:
            try:
                receipt = frame.record_result(result, session, platform, uncertain)
                if receipt is not None:
                    semantic_options["semantic_receipt"] = receipt
            except Exception as exc:  # noqa: BLE001 - An optional note must never reopen an already committed edit.
                replies.diagnose(self.output, identifier, "semantic_metadata", exc)
        if current_attempt():
            result = replies.render(result, request.language, blocked=uncertain)
        self.tasks.update(identifier, state, result, uncertain=uncertain, terminal=True, **semantic_options)
        # Playback rides after the lease: releasing is what stops a browser that is
        # already playing, so the clips have to go out once the lock is gone.
        return trajs

    @timed("recovery.resolve", component="brain.web")
    def _maybe_recover(self, session, request):
        """Ask the independent R round only for a chained continuation."""
        unified = getattr(self.config, "context_mode", "v2") in {"v3", "v3.1"}
        interrupted = unified and bool(getattr(session, "pending_conversation_turn_id", None)
                                       or getattr(session, "pending_step_ledger", None))
        if interrupted:
            # A blocked retry must not overwrite the old ledger in _record.
            session.fusion_context["interrupted_checkpoint"] = True
        platform = getattr(session, "platform", None)
        if (getattr(session, "sync_state", None) == "unknown"
                or getattr(platform, "lease_uncertain", False)
                or getattr(platform, "lease_state", None) == "unknown"):
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "当前场景或租约状态待核验，不能自动恢复或开始新任务。",
                    "error": {"code": "session_reconciliation_required", "message": "unknown scene or lease"}}
        if getattr(session, "pending_execution_request", None):
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "上一执行请求尚待核验，不能自动重试。",
                    "error": {"code": "conversation_recovery_pending_ledger", "message": "pending execution request"}}
        if not unified and not getattr(self.config, "conversation_recovery_enabled", True):
            return request.command
        memory = getattr(session, "conversation_memory", None)
        fusion = getattr(getattr(self.app, "provider", None), "fusion_router", None) is not None
        chain = memory.active_failure_chain if memory is not None else None
        if fusion and memory is not None:
            chain = memory.unresolved_chain
        # Unknown effects cannot be escaped by a new-task flag or a preview.
        if chain is not None and chain.state.value == "blocked_reconciliation":
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "当前失败链仍待现场核验，请先处理恢复状态。",
                    "error": {"code": "conversation_recovery_blocked", "message": chain.state.value}}
        if interrupted:
            return _interrupted_v3_reply(session, request)
        # A checkpointed composite ledger without a finalized outer turn means
        # the process may have died between a child side effect and its final
        # receipt.  Do not let the next user message invoke R or replay it;
        # existing lease/publication reconciliation must establish the effect.
        if chain is None and getattr(session, "pending_step_ledger", None):
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "上一次分步任务尚未完成现场核验，不能自动重试；请先处理恢复状态。",
                    "error": {"code": "conversation_recovery_pending_ledger",
                              "message": "pending composite step ledger"}}
        if unified:
            if request.change_kind != "scene_edit":
                return request.command
            if self.config.context_mode == "v3.1":
                from ..context_v3.manifest.entry import prepare
            else:
                from ..context_v3.entry import prepare
            # The diagnostic and the interrupted instruction can both still
            # appear in recent history. Do not offer either as source text for
            # follow_up. A newly activated goal starts its own revision list.
            if memory is not None and any(
                    t.final_error_code == "conversation_checkpoint_interrupted"
                    and any(r.turn == t.turn_id for r in memory.goals.revisions)
                    for t in memory.recent_turns):
                from copy import copy
                session.fusion_context["forced_fresh"] = True
                request = copy(request)
                request.new_task = True
            return prepare(self, session, request)
        if chain is not None and getattr(request, "new_task", False):
            chain.state = type(chain.state).SUPERSEDED
            chain.latest_question = None
            session.last_recovery_evidence = None
            return request.command
        from ..scene.initial_robot import recover_initial_robot_name
        initial_correction = recover_initial_robot_name(
            session, request.command, getattr(self.app, "robot_assembly", None),
            getattr(self.config, "conversation_recovery_max_failed_user_turns", 5))
        if initial_correction is not None:
            session.last_recovery_evidence = initial_correction
            chain.latest_question = None
            return initial_correction["effective_instruction"]
        if fusion:
            from .goal_input import cancel_goal, goal_input
            ctx = session.fusion_context
            current = goal_input(session, request, self.app.provider,
                                 limit=getattr(self.config, "conversation_recovery_max_failed_user_turns", 5))
            if current is not None:
                return current
        catalog = getattr(getattr(self.app, "pipeline", None), "asset_catalog", None)
        if not fusion and chain is not None:
            # Only legacy routing looks up scene vocabulary before U.
            from ..semantics.recovery_routing import continuation_candidate, independent_task_candidate
            recovery_names = [name for item in getattr(catalog, "models", ())
                              for name in (item.name, getattr(item, "display_name", None),
                                           getattr(item, "display_name_chinese", None), *item.aliases) if name]
            for obj in getattr(getattr(session, "scene", None), "objects", ()):
                recovery_names.append(obj.object_name_in_scene)
                recovery_names.extend(component.properties.get("semantic_name") for component in obj.components
                                      if component.component_type == "Semantic")
            if independent_task_candidate(request.command, asset_names=recovery_names):
                chain.state = type(chain.state).SUPERSEDED
                chain.latest_question = None
                session.last_recovery_evidence = None
                return request.command
        if (chain is not None and not fusion
                and not continuation_candidate(request.command, asset_names=recovery_names)) and chain.state.value in {
                "waiting_user", "resolving", "blocked_environment",
                "blocked_system", "exhausted"}:
            try:
                preview = self.app.pipeline.understand_turn(
                    request.command, scene=session.scene, dialogue=session.dialogue,
                    arrangement_index=getattr(session, "arrangement_index", None),
                    original_context=session.original_understanding_context(), mode_context=getattr(session, "mode_context", lambda: None)())
                payload = {
                    "scene_edit": getattr(preview, "scene_edit", None),
                    "scene_query": getattr(preview, "scene_query", None),
                    "robot_task": getattr(preview, "task_intent", None),
                    "session_control": getattr(preview, "session_control", None),
                }
                complete = getattr(preview, "status", None) == "accepted" and any(
                    (key == "scene_edit" and value is not None and bool(getattr(value, "operations", None)))
                    or (key == "scene_query" and value is not None and getattr(value, "query_type", None))
                    or (key == "robot_task" and value is not None and bool(getattr(value, "operations", None)))
                    or (key == "session_control" and value is not None and getattr(value, "action", None))
                    for key, value in payload.items())
                if complete:
                    chain.state = type(chain.state).SUPERSEDED
                    chain.latest_question = None
                    session.last_recovery_evidence = None
                    return request.command
            except Exception:
                # Preview is advisory only.  Any provider/schema failure must
                # leave the durable chain untouched and use the normal recovery
                # path below, preserving the historical safety behavior.
                pass
        # Only a short continuation is allowed to reach the recovery model
        # after a segment may have had side effects.  A complete instruction
        # accepted by the side-effect-free preview above is a new task and has
        # already superseded the old chain.  Keep the replay guard for short
        # supplements, because they do not contain enough information to
        # safely construct a non-repeating remainder.
        if chain is not None and any(item.confirmed_effects for item in chain.step_ledger):
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "clarification_required", "executed": False,
                    "clarification_question": "上一控制段已执行部分命令，不能整段重放。请查看逐命令结果，明确提交未完成部分作为新任务。",
                    "reply": "上一控制段已执行部分命令，不能整段重放。请查看逐命令结果，明确提交未完成部分作为新任务。",
                    "error": {"code": "execution_partial_requires_new_task", "message": "partial segment replay blocked"}}
        if chain is not None and chain.state.value in {"blocked_environment", "blocked_system", "blocked_reconciliation"}:
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "当前失败链仍待核验，不能自动重试；请先处理恢复状态。",
                    "error": {"code": "conversation_recovery_blocked", "message": chain.state.value}}
        max_failed_turns = getattr(self.config, "conversation_recovery_max_failed_user_turns", 5)
        # Check exhaustion before the generic lifecycle-state gate.  An
        # exhausted chain must not fall through as if this were a fresh task;
        # otherwise a bare follow-up could silently reopen the old intent
        # without an explicit new_task decision.
        if chain is not None and (
                chain.state.value == "exhausted"
                or (chain.state.value in {"waiting_user", "resolving"}
                    and len(chain.failed_user_turn_ids) >= max_failed_turns)):
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "clarification_question": "同一问题已达到恢复次数上限，请重新开始一个任务。",
                    "reply": "同一失败链已达到恢复次数上限，请重新开始一个任务。",
                    "error": {"code": "conversation_recovery_exhausted", "message": "failure chain exhausted"}}
        if chain is None or chain.state.value not in {"waiting_user", "resolving"}:
            return request.command
        provider = getattr(self.app, "provider", None)
        if provider is None or not hasattr(provider, "recover_failure"):
            chain.state = type(chain.state).BLOCKED_ENVIRONMENT
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "当前恢复解释器不可用，原失败链未改变。",
                    "error": {"code": "failure_context_provider_missing", "message": "recovery provider unavailable"}}
        from ..models.failure_context import FailureContextHistoryItem, FailureContextRequest, PendingAddition
        if fusion:
            from ..session.fusion_memory import project_recovery
            # Construct only language evidence. Do not serialize a full Scene,
            # old commands and receipts just to throw them away after validation.
            recovery_inputs = project_recovery(memory, chain)
        else:
            recovery_inputs = dict(
                history=[FailureContextHistoryItem(
                    turn_id=t.turn_id, user=t.raw_user_text, assistant=t.assistant_final_text,
                    outcome=t.final_outcome, error_code=t.final_error_code,
                    effective_instruction=t.effective_instruction,
                    effects=t.effect_evidence.model_dump(mode="json")) for t in memory.recent_turns],
                latest_task_draft=chain.semantic_draft.model_dump(mode="json") if chain.semantic_draft else {},
                step_ledger=[item.model_dump(mode="json", exclude={"understanding_evidence"})
                             for item in chain.step_ledger],
                unresolved_slots=(chain.semantic_draft.unresolved_slots if chain.semantic_draft else []),
                current_scene_context={"scene_digest": digest(session.scene) if session.scene else None},
                policy_summary=chain.policy_snapshot)
        actions = ["continue_task", "revise_task", "new_task", "ask_user", "cancel_chain"]
        if fusion and chain.state.value == "waiting_user":
            actions.append("append_task")
        payload = FailureContextRequest(
            current_user_text=request.command, root_failure_turn_id=chain.root_failure_turn_id,
            allowed_recovery_actions=actions,
            **recovery_inputs)
        # Never truncate a negation, unit, target or step ledger to fit a
        # prompt budget.  Ask the user to simplify instead and leave the
        # existing chain untouched; this is still one recovery attempt, not a
        # provider call or an automatic retry loop.
        serialized_payload = json.dumps(payload.model_dump(mode="json"), ensure_ascii=False,
                                         separators=(",", ":"))
        if len(serialized_payload) > self.config.conversation_recovery_max_input_chars:
            chain.state = type(chain.state).WAITING_USER
            if fusion:
                ctx["intent"] = "ask"
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "clarification_required", "executed": False,
                    "clarification_question": "补充信息过长，请保留对象、数量、方向和距离等关键条件后重新说明。",
                    "reply": "恢复上下文超过安全预算，未截断关键条件；请简化补充说明后重试。",
                    "error": {"code": "context_budget_exceeded", "message": "failure context input budget exceeded"}}
        chain_revision = chain.lifecycle_revision
        try:
            resume_decision = None
            if fusion:
                from ..semantics.recovery_frame import answer_selection
                from ..session.fusion_memory import retry_rejected_step
                snapshot = (_read_only_identity(session, request).get("sceneDigest")
                            if getattr(request, "sceneDigest", None) else None)
                resume_decision = retry_rejected_step(chain, memory, request.command, snapshot)
                if not resume_decision:
                    resume_decision = answer_selection(chain, request.command,
                        scene_digest=snapshot, catalog_revision=getattr(catalog, "revision", None))
                    if resume_decision is not None:
                        ctx["direct_answer"] = True
            chain.state = type(chain.state).RESOLVING
            call_offset = len(getattr(provider, "calls", []))
            try:
                decision = resume_decision or provider.recover_failure(payload)
            finally:
                # R runs before U resets the provider's diagnostics. Persist
                # its real input/output now, including rejected responses.
                if getattr(self, "output", None) is not None:
                    key = hashlib.sha256(request.clientRequestID.encode("utf-8")).hexdigest()
                    durable_json(self.output / request.sessionID / "conversation" / "recovery" / f"{key}.json", {
                        "client_request_id": request.clientRequestID,
                        "request": payload.model_dump(mode="json"),
                        "raw_response": (None if resume_decision else
                                         getattr(provider, "last_raw_text", {}).get("failure_context")),
                        "parsed_response": (resume_decision.model_dump(mode="json") if resume_decision else
                                            getattr(provider, "last_raw_values", {}).get("failure_context")),
                        "source": "step_ledger" if resume_decision else "provider",
                        "model_calls": [c for c in getattr(provider, "calls", [])[call_offset:]
                                        if c.get("stage") == "failure_context"],
                    })
            if chain.lifecycle_revision != chain_revision:
                raise ValueError("failure_context_chain_revision_conflict")
            from ..semantics.recovery_guard import validate_recovery_decision, validate_recovery_scope
            validate_recovery_decision(decision, root_failure_turn_id=chain.root_failure_turn_id,
                                       known_turn_ids=({t.turn_id for t in memory.recent_turns} |
                                                       ({chain.root_failure_turn_id} if fusion else set())),
                                       completed_step_ids={x.step_id for x in chain.step_ledger if x.completed_outcome},
                                       allowed_actions=set(payload.allowed_recovery_actions))
            validate_recovery_scope(decision, root_instruction=chain.root_instruction,
                                    latest_task_draft=chain.semantic_draft.model_dump(mode="json")
                                    if chain.semantic_draft else None,
                                    current_user_text=request.command)
        except Exception as exc:
            if fusion:
                ctx["intent"] = "ask"
            chain.state = type(chain.state).WAITING_USER if fusion else type(chain.state).BLOCKED_SYSTEM
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "无法安全核验这次补充说明，原失败链保持不变。",
                    "error": {"code": "failure_context_invalid", "message": str(exc)}}
        if fusion and isinstance(decision, PendingAddition):
            from .goal_input import queue_addition
            return queue_addition(session, request, chain, decision)
        if decision.decision == "ask_user":
            if fusion:
                ctx["intent"] = "ask"
            chain.latest_question = decision.question
            chain.state = type(chain.state).WAITING_USER
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "clarification_required", "executed": False,
                    "clarification_question": decision.question,
                    "reply": decision.question,
                    "error": {"code": "failure_context_ask_user", "message": decision.question}}
        if decision.decision == "cancel_chain":
            if fusion:
                return cancel_goal(session, request)
            chain.state = type(chain.state).CANCELLED
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "clarification_required", "executed": False,
                    "reply": "已取消当前失败链。", "error": {"code": "failure_chain_cancelled", "message": "cancelled"}}
        if decision.decision == "new_task":
            if fusion:
                from .goal_input import supersede
                return supersede(session, request, chain)
            chain.state = type(chain.state).SUPERSEDED
            chain.latest_question = None
            return request.command
        if fusion:
            ctx.update(resume=True, intent="refine" if decision.decision == "continue_task" else "revise",
                       change_action=any(a.field == "operation" for a in decision.amendments))
        chain.state = type(chain.state).WAITING_USER
        # R provides evidence, never execution authority. A selection may
        # amend a validated step, other changes need a new interpretation.
        from ..session.conversation_memory import SemanticDraft
        draft = chain.semantic_draft
        if draft is None:
            draft = SemanticDraft(source_request_id=chain.root_failure_turn_id,
                                  validity="partial_semantics")
        canonical = dict(draft.canonical_turn or {})
        canonical["effective_instruction"] = decision.resolved_instruction
        known_fields = list(draft.known_fields)
        field_provenance = list(draft.field_provenance)
        confirmed_bindings = list(draft.confirmed_bindings)
        for amendment in decision.amendments:
            field = amendment.field
            if field not in known_fields:
                known_fields.append(field)
            provenance = {
                "subject_role": amendment.subject_role,
                "field": field,
                "value": amendment.value,
                "source_turn_id": amendment.evidence.get("turn_id", request.clientRequestID),
                "evidence": dict(amendment.evidence),
            }
            field_provenance.append(provenance)
            if field in {"selection", "target", "reference"}:
                if fusion:
                    confirmed_bindings = [b for b in confirmed_bindings if
                        (b.get("subject_role"), b.get("field")) != (amendment.subject_role, field)]
                confirmed_bindings.append({"subject_role": amendment.subject_role,
                                           "field": field, "value": amendment.value,
                                           "source_turn_id": provenance["source_turn_id"]})
        chain.semantic_draft = draft.model_copy(update={
            "validity": "partial_semantics",
            "canonical_turn": canonical,
            "known_fields": known_fields,
            "confirmed_bindings": confirmed_bindings,
            "field_provenance": field_provenance,
            "execution_authority": "none",
        })
        session.last_recovery_evidence = {
            "raw_current_user_text": request.command,
            "source_turn_ids": [item.turn_id for item in memory.recent_turns],
            "base_instruction": chain.root_instruction,
            "effective_instruction": decision.resolved_instruction,
            "accepted_amendments": [item.model_dump(mode="json") for item in decision.amendments],
            "field_sources": {item.field: item.evidence.get("turn_id", "current") for item in decision.amendments},
            "scope": decision.scope,
            "base_instruction_digest": hashlib.sha256(chain.root_instruction.encode("utf-8")).hexdigest(),
            "draft_digest": hashlib.sha256(json.dumps(payload.latest_task_draft, ensure_ascii=False,
                                                       sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
            "recovery_decision_digest": hashlib.sha256(json.dumps(decision.model_dump(mode="json"),
                                                                    ensure_ascii=False, sort_keys=True,
                                                                    separators=(",", ":")).encode("utf-8")).hexdigest(),
        }
        return decision.resolved_instruction

    @timed("conversation.finalize", component="brain.web")
    def _record_conversation_turn(self, request, task_id, result, scene_before_digest, uncertain,
                                  *, raw_user_command=None):
        """Persist one outer user turn and update the bounded failure chain.

        This is deliberately outside the normal Qwen prompt path: recording a
        turn does not make its text part of the next ordinary task request.
        """
        unified = getattr(self.config, "context_mode", "v2") in {"v3", "v3.1"}
        original = conversation = None
        checkpointed = False
        try:
            session = self.app.get_session(request.sessionID)
            memory = session.conversation_memory
            turn_id = f"web-{task_id}"
            error = result.get("error") or {}
            ctx = getattr(session, "fusion_context", {})
            previous_id = getattr(session, "pending_conversation_turn_id", None)
            ledger = session.pending_step_ledger
            interrupted = unified and ctx.get("interrupted_checkpoint")
            if unified:
                if (interrupted or previous_id and previous_id != turn_id) and not (
                        interrupted and not uncertain and error.get("code") == "conversation_checkpoint_interrupted"):
                    # A lease, digest or execution fence is still in effect.
                    return {"continuation_available": False, "reconciliation_required": True}
                # Stage all mutations, including finalize(), on a private copy.
                # A failed checkpoint leaves the live state as guarded as disk.
                original = memory
                session.conversation_memory = memory = memory.model_copy(deep=True)
            outcome = str(result.get("outcome") or "failed")
            after = digest(session.scene) if session.scene is not None else None
            recovery_context = result.get("recovery_context") or {}
            lease_state = recovery_context.get("lease_state")
            effect_unknown = bool(uncertain or lease_state in {"unknown", "quarantine"})
            effect = {
                # A digest that happens to match is not proof that an unknown
                # transaction or control attempt had no effect.  Preserve the
                # uncertainty until the existing reconciliation path supplies
                # authoritative evidence.
                "scene_effect": "unknown" if effect_unknown else (
                    "committed" if after != scene_before_digest
                    else "none_confirmed"),
                "execution_effect": "unknown" if effect_unknown else (
                    "simulation_discarded" if (result.get("execution") or {}).get("simulation_discarded")
                    else "partial_confirmed" if (result.get("execution") or {}).get("effect") == "partial"
                    else "completed" if result.get("executed") else "not_started"),
                "execution_environment": ("isolated_simulation" if (result.get("execution") or {}).get("simulation_discarded")
                                          else "unknown"),
                "holding_state": "unknown",
                "publication_state": "unknown" if effect_unknown else (
                    "published" if result.get("artifacts") else "none"),
                "lease_state": lease_state,
                "transaction_id": recovery_context.get("transactionID"),
                "evidence_source": ["gateway_task_result", "session_checkpoint"],
            }
            from ..session.conversation_memory import (ConversationTurn, EffectEvidence,
                                                        FailureChainState, SemanticDraft,
                                                        RecoveryEvidence,
                                                        SelectionDecision)
            raw_user_command = raw_user_command or request.command
            turn = ConversationTurn(
                turn_id=turn_id, session_id=request.sessionID,
                sequence=len(memory.recent_turns) + len(memory.archived_turn_ids) + 1,
                client_request_id=request.clientRequestID, web_task_id=str(task_id),
                raw_user_text=raw_user_command,
                effective_instruction=request.command,
                assistant_final_text=str(result.get("reply") or ""),
                final_outcome=outcome, final_error_code=error.get("code"),
                final_stage="web.execute", child_request_ids=[str(x.get("request_id")) for x in (result.get("metrics") or {}).get("steps", [])
                                                               if x.get("request_id") and not x.get("reused")],
                scene_before={"digest": scene_before_digest} if scene_before_digest else None,
                scene_after={"digest": after} if after else None,
                scene_commit_status="changed" if after != scene_before_digest else "unchanged",
                execution_status="executed" if result.get("executed") else "not_executed",
                executed=bool(result.get("executed")),
                publication_status="published" if result.get("artifacts") else "none",
                lease_status=(result.get("recovery_context") or {}).get("lease_state"),
                effect_evidence=EffectEvidence.model_validate(effect),
                recovery_evidence=(RecoveryEvidence.model_validate(session.last_recovery_evidence)
                                   if getattr(session, "last_recovery_evidence", None) else None),
                auto_selection_decisions=[SelectionDecision.model_validate(item) for item in
                                         (result.get("metrics") or {}).get("selection_decisions", [])],
                step_ledger=[] if interrupted else [item.model_copy(deep=True) for item in ledger],
            )
            # Planning-only delivery is successful interpretation, not a
            # failed execution. It must not create an R chain or authorize
            # later replay. Unknown external effects still require recovery.
            failed = outcome in {"failed", "clarification_required"} or effect_unknown
            fusion = getattr(getattr(self.app, "provider", None), "fusion_router", None) is not None
            active = memory.unresolved_chain if fusion else memory.active_failure_chain
            continuous = fusion and getattr(self.config, "context_mode", "v2") == "v3.1"
            technical = bool(continuous and not effect_unknown and replies.technical(result))
            if (continuous and active and active.state == FailureChainState.EXHAUSTED
                    and ctx.get("cd") and not ctx["cd"].snapshot.blocked and not effect_unknown):
                active.state = FailureChainState.WAITING_USER
            if ctx.get("cd"):
                turn.context_facts = list(ctx["cd"].facts)
            if interrupted:
                _retire_interrupted_work(memory, turn)
            elif technical:
                # A service incident cannot consume a user clarification or
                # retire a previously confirmed choice. Keep the turn for audit.
                memory.upsert_turn(turn)
            elif fusion and (ctx.get("queued") or ctx.get("proposal_question")
                           or ctx.get("intent") in {"cancel", "status"}):
                memory.upsert_turn(turn)
            elif (result.get('execution') or {}).get('simulation_discarded') and not effect_unknown:
                # Failed simulation is diagnostic history, not a resumable
                # partially executed physical task. Next input starts normally.
                memory.upsert_turn(turn)
                if active is not None:
                    active.state = FailureChainState.CANCELLED
                    active.latest_question = None
            elif failed and active is not None and active.state in {
                    FailureChainState.EXHAUSTED, FailureChainState.CANCELLED,
                    FailureChainState.BLOCKED_RECONCILIATION,
                    FailureChainState.BLOCKED_ENVIRONMENT, FailureChainState.BLOCKED_SYSTEM}:
                # A bounded/exhausted or cancelled chain is not silently reopened
                # by a bare follow-up.  A new complete task is handled by the
                # explicit new_task decision and starts a fresh root.
                memory.upsert_turn(turn)
            elif failed:
                draft = SemanticDraft(
                    source_request_id=str(request.clientRequestID),
                    validity="partial_semantics" if outcome == "clarification_required" else "unparsed",
                    canonical_turn={k: result.get(k) for k in ("turn_kind", "scene_id", "scene_version", "execution_capability") if result.get(k) is not None},
                    unresolved_slots=[str(result.get("clarification_question"))] if result.get("clarification_question") else [],
                    execution_authority="none")
                chain = memory.begin_failure(turn, question=result.get("clarification_question"), continuous=continuous,
                                     draft=draft,
                                             policy={"prefer_auto_resolve": bool(getattr(session, "prefer_auto_resolve", False)),
                                             "max_failed_user_turns": self.config.conversation_recovery_max_failed_user_turns})
                if uncertain or (result.get("recovery_context") or {}).get("lease_state") in {"unknown", "quarantine"}:
                    chain.state = FailureChainState.BLOCKED_RECONCILIATION
                chain.capture_steps(turn, result, context=ctx if fusion else None)
                if fusion and not effect_unknown and (ctx.get("resume") or ctx.get("awaiting_selection")):
                    from ..semantics.recovery_frame import remember_selection
                    remember_selection(chain, ctx.get("awaiting_selection"), scene_digest=after,
                        catalog_revision=getattr(getattr(session.pipeline, "asset_catalog", None), "revision", None))
                chain.selection_decisions = list(turn.auto_selection_decisions)
            elif active is not None and active.state not in {
                    FailureChainState.EXHAUSTED, FailureChainState.BLOCKED_RECONCILIATION,
                    FailureChainState.SUPERSEDED}:
                active.state = FailureChainState.RESOLVED
                active.latest_question = None
                memory.upsert_turn(turn)
            else:
                memory.upsert_turn(turn)
            if fusion and not interrupted:
                if not technical or getattr(ctx.get("cd"), "activated", False):
                    memory.goals.record(session, turn, result, uncertain=effect_unknown)
                if ctx.get("cd") and (not technical or ctx["cd"].activated):
                    from ..context_v3.journal import finalize
                    finalize(session, result, effect_unknown)
            if unified:
                # SessionStore atomically replaces a single file containing
                # the scene, final memory and both cleared recovery fences.
                session.pending_conversation_turn_id = None
                session.pending_step_ledger = []
            self.app._save_session(request.sessionID)
            checkpointed = True
            chain = memory.active_failure_chain
            conversation = {
                "turn_id": turn.turn_id,
                "root_failure_turn_id": chain.root_failure_turn_id if chain else None,
                "chain_state": chain.state.value if chain else None,
                "failed_user_turns": chain.failed_user_turn_count if chain else 0,
                "max_failed_user_turns": None if continuous else self.config.conversation_recovery_max_failed_user_turns,
                "continuation_available": bool(not effect_unknown and (
                    (result.get("recovery") or {}).get("can_retry")
                    or (continuous and memory.manifest and not memory.manifest.blocked
                        and memory.manifest.state in {"waiting_user", "planned_only"})
                    or chain and chain.state.value == "waiting_user")),
                "prefer_auto_resolve": bool(getattr(session, "prefer_auto_resolve", False)),
            }
            from ..session.conversation_journal import ConversationJournal
            extra = {}
            if interrupted:
                extra["interrupted_turn_id"] = previous_id
                extra["interrupted_step_ledger"] = [row.model_dump(mode="json") for row in ledger]
            if fusion:
                extra["goals"] = memory.goals.model_dump(mode="json")
                if ctx.get("cd"):
                    extra["context_decomposition"] = ctx["cd"].trace()
                    extra["pending_context"] = [p.model_dump(mode="json") for p in memory.pending_context]
                conversation.update(goal_id=memory.goals.goal_id, lifecycle=memory.goals.lifecycle)
            ConversationJournal(self.app.store.directory(request.sessionID)).write(
                turn.turn_id, {"turn": turn.model_dump(mode="json"), "conversation": conversation, **extra})
            # V2 retains its original journal-first ledger hand-off.
            if not unified and getattr(session, "pending_step_ledger", None):
                session.pending_step_ledger = []
                self.app._save_session(request.sessionID)
            session.last_recovery_evidence = None
            return conversation
        except Exception as exc:
            # Auditing must never turn a completed task into a second failure;
            # preserve the task result and leave the diagnostic in the server log.
            if original is not None and not checkpointed:
                session.conversation_memory = original
                session.pending_conversation_turn_id = previous_id
                session.pending_step_ledger = ledger
            code = "conversation_journal_write_failed" if unified and checkpointed else "conversation_memory_write_failed"
            self.progress[task_id] = f"{code}:{exc}"
            if unified:
                import logging
                result.setdefault("metrics", {})["memory_warning"] = {
                    "code": code, "diagnostic_id": f"task-{task_id}"}
                logging.getLogger(__name__).exception("Conversation persistence failed for task %s", task_id)
            return conversation if unified and checkpointed else None

    @staticmethod
    def _step_mark(index):
        marks = "①②③④⑤⑥⑦⑧⑨⑩"
        return marks[index - 1] if 1 <= index <= len(marks) else f"第 {index} 步 "

    # The one turn record has to carry one verdict for the whole sentence, so the
    # loudest thing that happened wins: an unexecuted plan outranks a purely
    # informational answer because it is the step the user still has to act on.
    COMPOSITE_PRIORITY = ("failed", "clarification_required", "scene_updated",
                          "plan_ready", "robot_configured", "answered")
    # The control end reads the grasp point and the drop point off RGB-D pixels, so both
    # move a centimetre or so between attempts while a grasp inside a basket only
    # tolerates about two -- one measured refusal put the gripper base 0.05 mm from the
    # basket wall and ruled out all eleven placement heights.  Every code here is the control
    # saying it did not land the skill (空爪、途中掉物、未执行放置), so the step wrote no
    # world back, the next attempt rebuilds its simulator from the unchanged browser
    # document, and repeating it buys another sample rather than another side effect.
    # Judgments about the plan itself -- a collision refusal raised before anything ran
    # -- are not repeated, because resampling the same pixels cannot change geometry.
    # ``PATH_CONSTRAINT_INFEASIBLE`` is in the retryable set even though it is a planning
    # refusal, because the state it refuses to leave is this attempt's own physics: job 79
    # ran approach/pick/lift_up and then found the carried apple 0.324 mm inside the tray
    # wall, a resting-contact depth the Cartesian retreat cannot start from.  Two attempts
    # before it had cleared the same command, so the sample -- not the geometry -- was the
    # variable.
    # ``97426b0`` put a wrist-camera re-estimate behind every visual ``approach``, and the
    # handle path estimates its pose off one VLM reply: both are refusals about a single
    # sample of pixels, which is what a retry resamples.
    RETRYABLE_EXECUTION_CODES = ("GRASP_NOT_CONFIRMED", "GRASP_DEPTH_SEARCH_FAILED", "GRASP_FAILED",
                                 "PLACEMENT_HEIGHT_SEARCH_FAILED", "PLACEMENT_PERCEPTION_FAILED",
                                 "PLACEMENT_REGION_UNOBSERVED", "WRIST_GRASP_REFINEMENT_FAILED",
                                 "HANDLE_POSE_ESTIMATION_FAILED", "PATH_CONSTRAINT_INFEASIBLE")
    MAX_STEP_ATTEMPTS = 5

    def decomposition(self, request, session):
        """Asset clicks are atomic; user dialogue is semantically decomposed."""
        if request.change_kind != "scene_edit":
            return None
        if getattr(getattr(self, "config", None), "context_mode", "v2") in {"v3", "v3.1"}:
            if self.config.context_mode == "v3.1":
                from ..context_v3.manifest.entry import activate
            else:
                from ..context_v3.entry import activate
            return activate(session)
        from ..models.task_decomposition import DecompositionClarification
        from ..scene.initial_robot import split_initial_robot
        initial_robot, command = split_initial_robot(request.command)
        ctx = getattr(session, "fusion_context", {})
        queued = session.conversation_memory.goals.queued_goals if ctx.get("resume") else []
        if ctx.get("spacing"):
            from ..contracts.decomposition import Subtask
            goals = session.conversation_memory.goals
            pair = goals.placement
            if (not pair or not goals.confirmed or not session.scene
                    or goals.confirmed.digest != digest(session.scene)
                    or pair.catalog_revision != getattr(session.pipeline.asset_catalog, "revision", None)):
                raise ValueError("failure_context_candidate_snapshot_changed")
            turn = pair.with_spacing(request.command, ctx["spacing"])
            ctx.update(amended_turn=turn, repaired_step=1, amendment_scope=ctx["edits"][0])
            return [Subtask(kind=turn.turn_kind, instruction=turn.instruction)]
        if ctx.get("reselect"):
            from ..contracts.decomposition import Subtask
            pending = session.conversation_memory.goals.pending_selection
            turn = pending.revise(ctx["reselect"], scene_digest=digest(session.scene) if session.scene else None,
                                  revision=getattr(session.pipeline.asset_catalog, "revision", None))
            ctx.update(amended_turn=turn, repaired_step=1, amendment_scope=ctx["edits"][0],
                       pending_selection=pending.model_copy(update={"turn": turn}))
            return [Subtask(kind=turn.turn_kind, instruction=turn.instruction)]
        if ctx.get("keep_choice"):
            from ..contracts.decomposition import Subtask
            saved = session.conversation_memory.goals.bound_choice
            # Re-planning is never permission to execute a saved proposal
            # after changing the service from planning to simulation.
            if (self.config.execution_enabled or not saved or not session.scene
                    or not saved.turn.task_intent or len(saved.turn.task_intent.operations) != 1
                    or set(saved.bindings) != {saved.turn.task_intent.operations[0].target}):
                raise ValueError("failure_context_candidate_snapshot_changed")
            saved.check_snapshot(digest(session.scene), getattr(session.pipeline.asset_catalog, "revision", None))
            turn = saved.turn.model_copy(deep=True)
            ctx.update(amended_turn=turn, repaired_step=1, amendment_scope=ctx["edits"][0],
                       ordered_bindings={role: [key] for role, key in saved.bindings.items()})
            return [Subtask(kind=turn.turn_kind, instruction=turn.instruction)]
        if ctx.get("permutation"):
            from ..contracts.decomposition import Subtask
            saved = session.conversation_memory.goals.reorderable
            turn, bindings = saved.permute(ctx["permutation"], request.command,
                scene_digest=digest(session.scene) if session.scene else None,
                revision=getattr(session.pipeline.asset_catalog, "revision", None))
            ctx.update(amended_turn=turn, repaired_step=1, amendment_scope=ctx["edits"][0],
                       ordered_bindings=bindings)
            return [Subtask(kind=turn.turn_kind, instruction=turn.instruction)]
        if ctx.get("member_priority"):
            from ..contracts.decomposition import Subtask
            group = session.conversation_memory.goals.shared_transfer
            bindings = group.bindings(ctx["member_priority"], session.scene,
                scene_digest=digest(session.scene) if session.scene else None,
                revision=getattr(session.pipeline.asset_catalog, "revision", None))
            if not bindings:
                ctx["intent"] = "ask"
                ctx.pop("member_priority")
                question = ("Several members tie. Which should go first?" if request.language in {"en", "en-US"}
                            else "有多个成员处在同一位置，请说明要先处理哪一个。")
                ctx["proposal_question"] = question
                raise _RecoveryReply({"outcome":"clarification_required", "executed":False,
                    "reply":question, "clarification_question":question,
                    "error":{"code":"grounding_ambiguous","message":question}})
            ctx.update(amended_turn=group.turn, repaired_step=1, amendment_scope=ctx["edits"][0],
                       ordered_bindings=bindings)
            return [Subtask(kind=group.turn.turn_kind, instruction=group.turn.instruction)]
        repaired = None
        if ctx.get("resume") and not initial_robot:
            from .goal_input import restore_selection
            repaired = restore_selection(session, digest(session.scene) if getattr(session, "scene", None) else None)
        deferred = []
        try:
            if repaired:
                from ..contracts.decomposition import Subtask
                steps = [Subtask(kind=repaired.turn_kind, instruction=repaired.instruction)]
                if queued:
                    # Only new text enters D. The amended action is already
                    # bound to the pending question and has a locked route.
                    ctx["deferred_split"] = True
                    deferred = session.pipeline.decompose_pending(queued[0], queued[1:])
            else:
                if queued:
                    value, *deferred = session.pipeline.decompose_pending(command or request.command, queued)
                else:
                    value = session.pipeline.decompose(command or request.command, scene=session.scene,
                        **({"dialogue": session.dialogue, "mode_context": session.mode_context()}
                           if isinstance(session, BrainSession) else {}),
                        original_instruction=request.command if initial_robot else None)
                if value is None:
                    return None
                steps = list(value.steps)
        except DecompositionClarification as exc:
            raise _RecoveryReply({"outcome": "clarification_required", "executed": False,
                                  "reply": str(exc), "clarification_question": str(exc),
                                  "error": {"code": "decomposition_ambiguous", "message": str(exc)}}) from exc
        if ctx.get("revision_action") == "grasp_only" and any(
                step.kind.value != "robot_task" for step in steps):
            from ..models.failure_context import hold_question
            from .goal_input import _question
            raise _RecoveryReply(_question("context_action_ambiguous",
                hold_question(getattr(request, "language", None) in {"en", "en-US"})))
        if ("continued_domain" in ctx and ctx["continued_domain"] != "robot_task"
                and any(step.kind.value == "robot_task" for step in steps)):
            # A language expansion may recover arguments but cannot grant
            # physical actuation to the continuation of a non-robot goal.
            text = ("Do you mean to edit the scene or have the robot act?"
                    if getattr(request, "language", None) in {"en", "en-US"} else
                    "请确认是修改场景，还是让机械臂操作？")
            raise _RecoveryReply({"outcome": "clarification_required", "executed": False,
                                  "reply": text, "clarification_question": text,
                                  "error": {"code": "context_action_ambiguous", "message": text}})
        if ctx.get("resume"):
            from ..models.fusion_domains import validate_resume
            memory = session.conversation_memory
            steps = validate_resume(steps, memory.active_failure_chain, ctx)
            for addition in deferred:
                ctx.setdefault("segment_starts", []).append(len(steps))
                steps.extend(addition.steps)
                ctx["consumed_queue"] = True
        if initial_robot:
            steps[0] = steps[0].model_copy(update={"instruction": f"使用 {initial_robot} " + steps[0].instruction})
        return steps

    def _prepare_scene_robot_composite(self, request, session, steps):
        """Parse the scene-prefix/robot-suffix once, before any child effects.

        Other mixed orderings and historical failure recovery keep their existing
        executor. A failed unified U is never retried through the old per-step U.
        """
        provider = session.pipeline.understanding
        if not hasattr(provider, "understand_composite") or session.last_recovery_evidence is not None:
            return None, None
        kinds = [step.kind.value for step in steps]
        from ..pipeline import _action_route_hint
        if any((hint := _action_route_hint(step.instruction)) and hint != step.kind.value
               for step in steps):
            # D is not authority to turn a direct scene move into a robot
            # suffix. The specialized composite grammar requires a robot
            # suffix, so use normal typed U for these steps instead.
            return None, None
        first_robot = next((i for i, kind in enumerate(kinds) if kind == "robot_task"), 0)
        if not first_robot or any(k not in {"scene_edit", "scene_layout"} for k in kinds[:first_robot]) \
                or len(kinds[first_robot:]) != 1:
            return None, None
        calls_start = len(getattr(provider, "calls", []))
        task = session.pipeline.understand_composite(request.command, scene=session.scene, dialogue=session.dialogue,
                                                    ordered_steps=[s.model_dump(mode="json") for s in steps],
                                                    arrangement_index=session.arrangement_index,
                                                    original_context=session.original_understanding_context(), mode_context=getattr(session, "mode_context", lambda: None)())
        from ..diagnostics import redact
        secret = self.config.api_key.get_secret_value() if self.config.api_key else None
        evidence = redact({"model_calls": list(getattr(provider, "calls", []))[calls_start:],
                           "raw_response": getattr(provider, "last_raw_text", {}).get("composite_understanding"),
                           "canonical_task": task.model_dump(mode="json")}, secret)
        return task.phases, evidence

    @timed("web.child_step", component="brain.web")
    def _run_step(self, session, platform, request, identifier, instruction, *, expected_turn_kind=None,
                  prepared_turn=None, exported=None):
        """One turn plus every side effect that turn is allowed to have.

        A scene edit commits inside ``app.handle``; an exported plan is dispatched
        here, after the live reading proves the browser still shows the world the
        plan was derived from.  Playback is deliberately not part of the step --
        the clips leave only once the lease does, so the caller keeps them.
        """
        from .camera_policy import choose_camera
        receipts_start=len(platform.receipts)
        if exported is None and getattr(session.pipeline, "v4_variant", None) and expected_turn_kind == "robot_task":
            from ..semantics.action_language import robot_arrangement
            cd = getattr(session, "fusion_context", {}).get("cd")
            parts = getattr(getattr(cd, "current", None), "parts", ())
            if session.fusion_context.get("visual_plan") or robot_arrangement(instruction) or any(robot_arrangement(p.instruction) for p in parts):
                from ..v4.runtime import truth_layout
                from ..context_v3.journal import finish
                result = truth_layout(self, session, request, instruction)
                if digest(platform.read_live(lease_snapshot=False)) != digest(session.scene):
                    session.sync_state = "unknown"
                    raise ValueError("gateway_scene_changed_during_task")
                session.fusion_context.setdefault("predictions", []).append({
                    "request_id": result["request_id"], "goal": instruction, "route": expected_turn_kind,
                    "planned_commands": [], "task_skills": result["task_skills"],
                    "outcome_before_dispatch": result["outcome"]})
                result.update(sceneDigest=digest(session.scene), scene_version=session.scene.scene_version,
                              scene_id=session.scene.scene_id, commitReceipts=list(platform.receipts))
                if cd:
                    finish(session, result, request_id=result["request_id"], receipts=[])
                return None, result, []
        prepared_kwargs = {"prepared_turn": prepared_turn} if prepared_turn is not None else {}
        turn_started = time.perf_counter()
        report = exported if exported is not None else self.app.handle(instruction, session_id=request.sessionID, origin="internal_step",
                                 expected_turn_kind=expected_turn_kind, **prepared_kwargs)
        timing = self.task_timing.setdefault(identifier, {})
        timing["understand_plan_s"] = timing.get("understand_plan_s", 0) + time.perf_counter() - turn_started
        camera_reason = None
        # Original derivation remaps the frozen original IDs, not the previous
        # branch's camera ID. Revalidate semantic binding on the confirmed scene.
        if session.scene is not None:
            session.camera_id, camera_reason = choose_camera(session.scene)
            platform.camera_id = session.camera_id
            self.camera_bindings[request.sessionID] = session.camera_id
        result = self.result(report, identifier)
        if report.run_status == "success" and getattr(report, "preview", None):
            if report.preview.get("visual_placement"):
                folder=self.output / "placement" / report.request_id
                result.update(visual_placement=True,observation_id=report.preview["observation_id"])
                result.setdefault("_artifact_paths",{}).update({
                    k:str(folder/v) for k,v in {"manifest":"manifest.json","placements":"placements.png",
                        "numbered":"numbered.png","rgb":"rgb.png","objects":"objects.json",
                        "order":"placement_order.json"}.items()})
            result.update(dispatchable=False, executed=False, outcome="plan_ready",
                          task_skills=report.preview["task_skills"], predicted=report.preview["predicted"])
        result["robot_mode"] = (report.metrics.get("planner_trace") or {}).get("robot_mode")
        result["camera_id"] = session.camera_id
        result["camera_selection_reason"] = camera_reason if session.scene is not None else "no_scene"
        # Even non-mutating plans must still refer to the live editor state.
        # A scene edit may have been committed during this task.  Compare the final
        # result with the browser's current world, not the lease's initial snapshot;
        # otherwise a successful generated-scene commit is reported as scene_changed.
        if session.scene is not None and digest(platform.read_live(lease_snapshot=False)) != digest(session.scene):
            session.sync_state = "unknown"
            raise ValueError("gateway_scene_changed_during_task")
        # Dispatch only against the world the plan was derived from, and only
        # after that reading: the runner rebuilds its simulator from the bytes
        # the browser is showing, so a stale document would execute a plan for
        # objects that are no longer there.
        trajs = []
        if getattr(session, "fusion_context", None) is not None:
            session.fusion_context["predictions"].append({
                "request_id": report.request_id, "goal": instruction,
                "route": expected_turn_kind, "planned_commands": (result.get("plan") or {}).get("commands", []),
                "outcome_before_dispatch": result["outcome"]})
        if exported is not None and self.camera_preview_only(request.sessionID):
            # The camera workspace is preview-only even when sim_truth execution
            # is enabled on the same instance, including the sequence adapter.
            result.update(dispatchable=False, executed=False, execution_enabled=False)
        if (result["outcome"] == "plan_ready" and result.get("dispatchable", True)
                and "commands" in report.artifacts):
            if result.get("plan", {}).get("schema_version") == "4.1":
                result["execution_unavailable_reason"] = "dual_arm_sequence_live_adapter_unavailable"
                if self.config.execution_link_root:
                    from ..adapters.subprocess_execution import stage_sequence_proposal
                    from ..contracts.commands_sequence_v41 import CommandsFileV41
                    commands = CommandsFileV41.model_validate(result["plan"])
                    envelope = session.prepare_sequence_execution_envelope(commands,
                        self.app.pipeline.control_skill_contract, session_id=report.session_id)
                    path = stage_sequence_proposal(self.config.execution_link_root, envelope,
                                                   Path(report.artifacts["commands"]).parent)
                    result["_artifact_paths"]["sequence_handoff"] = str(path)
                    result["artifacts"].append({"name": "sequence_handoff",
                        "url": f"/tasks/{identifier}/artifacts/sequence_handoff"})
                    result["handoff_status"] = "prepared"
                    result["reply"] = "双臂计划和 4.1 交付包已生成，当前执行入口仅支持 2.0，机械臂尚未执行。"
            elif self.execution() is not None:
                trajs = self.dispatch(session, platform, report, identifier, result)
        # The plan keeps its original CAS version, but the public result's
        # identity must describe the same confirmed world as its digest.
        # Execution may have committed another version after app.handle.
        if session.scene is not None:
            result.update(scene_id=session.scene.scene_id,
                          scene_version=session.scene.scene_version,
                          scene_sub_version=session.scene.scene_sub_version)
            result.update(robot_asset=session.robot_asset,
                          gripper_asset=session.gripper_asset,
                          camera_asset=session.camera_asset,
                          execution_capability=session.execution_capability if result.get("dispatchable",True) else "unsupported")
        result["sceneDigest"] = digest(session.scene) if session.scene else None
        result["commitReceipts"] = list(platform.receipts)
        # The unresolved proposal belongs to GoalMemory. Sending it again
        # as accomplished history after a revision can turn a prerequisite
        # into an imagined fact (or reintroduce a cancelled object).
        if (getattr(getattr(self.app, "provider", None), "fusion_router", None) is not None
                and not result.get("error") and (result.get("outcome") in {"scene_updated","answered",
                    "robot_configured"} or result.get("executed") is True)):
            history = session.dialogue.accepted_utterances
            session.dialogue.accepted_utterances = [*history, instruction][-session.conversation_memory.max_recent_turns:]
        if getattr(session, "fusion_context", {}).get("cd"):
            from ..context_v3.journal import finish
            finish(session, result, request_id=report.request_id, receipts=platform.receipts[receipts_start:])
        return report, result, trajs

    @staticmethod
    def _stopped_preparation(session, platform, request, identifier, error):
        """A dependency failed before starting this step. Keep all prior receipts."""
        from ..context_v3.journal import finish

        code = str(error).partition(":")[0]
        message = ("前一步没有提供这一步需要的对象或结果，本步骤未执行。"
                   if code == "context_step_result_unavailable" else "本步骤的引用或参数未通过核验，未执行。")
        result = dict(taskID=identifier, sessionID=request.sessionID, outcome="failed", executed=False,
                      reply=message, error={"code": code, "message": message,
                                          "details": {"diagnostic_id": f"task-{identifier}"}},
                      scene_commit_status="unchanged", commitReceipts=list(platform.receipts))
        if session.scene is not None:
            world = session.scene
            result.update(scene_id=world.scene_id, scene_version=world.scene_version,
                          scene_sub_version=world.scene_sub_version, sceneDigest=digest(world),
                          camera_id=session.camera_id)
        # This step produced no Control request, effects, or platform receipts.
        finish(session, result)
        return result

    @timed("web.composite", component="brain.web")
    def _run_steps(self, session, platform, request, identifier, steps, *, prepared_turns=None,
                   understanding_evidence=None):
        """Walk the subtasks in order, keeping whatever already landed.

        This is the 分一个做一个 policy: an ambiguous third step must not throw
        away two finished ones, and must not pretend the robot sat still either.
        So the loop stops at the first refusal and the reply names the step it
        stopped on.  The price is a visible intermediate world -- there is no
        rollback channel, and writing the old poses back would be a second set of
        side effects, not an undo.
        """
        from ..session.conversation_memory import StepLedgerEntry
        from ..models.task_decomposition import execution_segments
        cd = getattr(session, "fusion_context", {}).get("cd")
        if cd is not None:
            segment_sources = [s.clauses for s in cd.segments]
        elif prepared_turns is None:
            frozen = getattr(session, "fusion_context", {}).get("repaired_step", 1) - 1
            boundaries = getattr(session, "fusion_context", {}).get("segment_starts", ())
            tail, sources = execution_segments(steps[frozen:], starts=(pos - frozen for pos in boundaries))
            segment_sources = [[s.instruction] for s in steps[:frozen]] + sources
            steps = list(steps[:frozen]) + tail
        else:
            if len(steps) != len(prepared_turns) or any(
                    s.instruction != t.instruction or s.kind != t.turn_kind
                    for s, t in zip(steps, prepared_turns)):
                raise ValueError("composite_prepared_steps_mismatch")
            segment_sources = [[step.instruction] for step in steps]
        all_steps = list(steps)
        results, records, trajs = [], [], []
        prior_ledger = []
        if cd is not None and cd.prefix:
            from ..contracts.decomposition import Subtask
            prior_ledger = cd.prefix
            all_steps = [Subtask(instruction=r.instruction, kind=r.route_hint)
                         for r in prior_ledger] + all_steps
            segment_sources = [r.source_clauses for r in prior_ledger] + segment_sources
        chain = getattr(session, "conversation_memory", None)
        chain = chain.active_failure_chain if chain is not None else None
        if getattr(session, "last_recovery_evidence", None) and chain is not None:
            prior_ledger = [item.model_copy(deep=True) for item in chain.step_ledger
                            if item.completed_outcome]
        # Only skip a prefix when the recovered decomposition explicitly
        # reproduces the completed instructions.  If R returned only the
        # remaining suffix, nothing is skipped; this avoids accidentally
        # dropping a new task that happens to share an entity name.
        skip_count = 0
        if prior_ledger and len(all_steps) >= len(prior_ledger):
            def norm(value):
                return " ".join(str(value).split())
            if all(norm(all_steps[index].instruction) == norm(item.instruction)
                   for index, item in enumerate(prior_ledger)):
                skip_count = len(prior_ledger)
                records = [{"step": item.original_step_index, "kind": "reused",
                            "instruction": item.instruction,
                            "request_id": item.request_ids[-1] if item.request_ids else None,
                            "outcome": item.completed_outcome,
                            "attempts": 0, "executed": item.status == "executed_confirmed",
                            "verdict": "已完成（本轮不重放）", "commits": 0,
                            "artifacts": [], "state": "completed", "reused": True}
                           for item in prior_ledger]
        if prior_ledger and skip_count != len(prior_ledger):
            # R is required to return the complete repaired intent.  A suffix
            # that cannot be matched to the completed prefix is ambiguous: do
            # not risk replaying the old effects or guessing its step offset.
            raise ValueError("failure_context_completed_steps_unmatched")
        steps_to_run = all_steps[skip_count:]
        # Checkpoint the complete plan before the first child can commit a
        # scene or dispatch commands.  A crash between children therefore
        # leaves an inspectable ledger instead of an unexplained partial turn.
        session.pending_step_ledger = [item.model_copy(deep=True) for item in prior_ledger] + [StepLedgerEntry(
            step_id=f"step-{index}", original_step_index=index,
            source_clauses=list(segment_sources[index - 1]) if getattr(session, "fusion_context", None) else [],
            instruction=step.instruction, route_hint=step.kind.value, status="planned")
            for index, step in enumerate(steps_to_run, start=skip_count + 1)]
        if prepared_turns is not None:
            for ledger, turn in zip(session.pending_step_ledger, prepared_turns):
                ledger.canonical_turn = turn.model_dump(mode="json")
            session.pending_step_ledger[0].understanding_evidence = understanding_evidence
        self.app._save_session(request.sessionID)

        def checkpoint_step(ledger, record, report, result, attempts, receipts):
            if session.scene is not None:
                ledger.scene_after = {"scene_id": session.scene.scene_id,
                    "scene_version": session.scene.scene_version,
                    "scene_sub_version": session.scene.scene_sub_version,
                    "scene_digest": digest(session.scene)}
            record.update(scene_version_before=(ledger.scene_before or {}).get("scene_version"),
                          scene_version_after=(ledger.scene_after or {}).get("scene_version"),
                          scene_digest_before=(ledger.scene_before or {}).get("scene_digest"),
                          scene_digest_after=(ledger.scene_after or {}).get("scene_digest"))
            ledger.status = ("committed" if record.get("state") == "completed" and record["outcome"] == "scene_updated"
                             else "executed_confirmed" if record["executed"]
                             else "answered" if record["outcome"] == "answered"
                             else "clarification" if record["outcome"] == "clarification_required"
                             else "rejected" if record["outcome"] == "failed"
                             else "plan_ready_unexecuted" if record["outcome"] == "plan_ready"
                             else "not_run")
            if report is not None:
                ledger.request_ids.append(report.request_id)
            elif result.get("request_id"):
                ledger.request_ids.append(result["request_id"])
            ledger.attempts.append({"attempt": attempts, "outcome": record["outcome"],
                                    "executed": record["executed"], "error": result.get("error")})
            ledger.receipts.extend(receipts)
            execution = result.get("execution") or {}
            ledger.confirmed_effects = [str(item["command_id"]) for item in
                execution.get("steps", []) if item.get("status") == "success"]
            if execution.get("request_id"):
                ledger.control_run_ids = [str(execution["request_id"])]
            if execution.get("effect") == "unknown":
                ledger.status = "unknown"
            self.app._save_session(request.sessionID)

        for index, step in enumerate(steps_to_run, start=skip_count + 1):
            if getattr(session, "fusion_context", {}).get("repaired_step"):
                session.fusion_context["after_repaired_step"] = index > session.fusion_context["repaired_step"]
            ledger = session.pending_step_ledger[index - 1]
            ledger.status = "processing"
            if session.scene is not None:
                ledger.scene_before = {"scene_id": session.scene.scene_id,
                    "scene_version": session.scene.scene_version,
                    "scene_sub_version": session.scene.scene_sub_version,
                    "scene_digest": digest(session.scene)}
            ledger.task_revision += 1
            self.app._save_session(request.sessionID)
            advance("step", detail=f"{index}/{len(all_steps)}")
            self.progress[identifier] = f"拆分执行 {index}/{len(all_steps)} · {step.instruction}"
            receipts_before = len(platform.receipts)
            expected_kind = step.kind.value
            prepared_kwargs = ({"prepared_turn": prepared_turns[index - 1]}
                               if prepared_turns is not None else {})
            repair = getattr(session, "fusion_context", {})
            if getattr(session, "fusion_context", None) is not None:
                # Only a new, confirmed step in this message can supply an
                # implicit subject. Do not carry one across a queued message.
                repair.pop("immediate_predecessor", None)
                if (index > skip_count + 1 and records and expected_kind in {"scene_edit", "scene_query"}
                        and index - 1 not in repair.get("segment_starts", ())
                        and records[-1].get("outcome") in {"scene_updated", "simulation_completed"}):
                    repair["immediate_predecessor"] = records[-1].get("request_id")
            preparation_error = None
            if cd is not None:
                try:
                    prepared_kwargs["prepared_turn"] = cd.start(session, index)
                except ValueError as exc:
                    from ..context_v3.manifest.runtime import Run as ManifestRun
                    # Never catch the gateway, app.handle or dispatch here. Their
                    # uncertainty fences are handled by the outer transaction.
                    if (not isinstance(cd, ManifestRun) or not cd.current or cd.current.index != index - skip_count
                            or session.sync_state != "synchronized" or platform.lease_uncertain
                            or len(platform.receipts) != receipts_before
                            or not str(exc).startswith(("context_", "dialogue_reference_"))):
                        raise
                    preparation_error = exc
            elif index == repair.get("repaired_step") and repair.get("amended_turn"):
                prepared_kwargs["prepared_turn"] = repair["amended_turn"]
            if preparation_error is not None:
                attempts, report, step_trajs = 0, None, []
                result = self._stopped_preparation(session, platform, request, identifier, preparation_error)
            else:
                with span("web.step_attempt", source="web/service.py:AgentService._run_steps", step_index=index, attempt=1):
                    report, result, step_trajs = self._run_step(session, platform, request, identifier, step.instruction,
                                                               expected_turn_kind=expected_kind, **prepared_kwargs)
                attempts = 1
            while (0 < attempts < self.MAX_STEP_ATTEMPTS and len(platform.receipts) == receipts_before
                   and (result.get("error") or {}).get("code") in self.RETRYABLE_EXECUTION_CODES
                   and self._retry_allowed(result)):
                attempts += 1
                self.progress[identifier] = f"拆分执行 {index}/{len(all_steps)} · 第 {attempts} 次尝试 · {step.instruction}"
                with span("web.retry", source="web/service.py:AgentService._run_steps", step_index=index, attempt=attempts):
                    report, result, step_trajs = self._run_step(session, platform, request, identifier, step.instruction,
                                                               expected_turn_kind=expected_kind, **prepared_kwargs)
            trajs += step_trajs
            repair.pop("immediate_predecessor", None)
            results.append(result)
            record = {"step": index, "segment_id": f"segment-{index}",
                      "source_instructions": segment_sources[index - 1],
                      "execution": result.get("execution"),
                      "robot_mode": result.get("robot_mode"),
                      "kind": getattr(getattr(report, "turn_kind", None), "value", getattr(report, "turn_kind", None)) or step.kind.value,
                      "decomposition_kind": step.kind.value, "instruction": step.instruction,
                      "request_id": report.request_id if report is not None else result.get("request_id"), "outcome": result["outcome"],
                      "attempts": attempts,
                      "executed": bool(result.get("executed")), "verdict": self.verdict(result),
                      # A rejected receipt is the gateway saying "nothing landed", so it must not
                      # be counted as a commit: the step that drew it changed no world.
                      "commits": sum(1 for item in platform.receipts[receipts_before:]
                                     if item.get("status") == "committed"),
                      "artifacts": sorted(result.get("_artifact_paths") or {})}
            # A later edit can change the answer. Preserve the reply read
            # against this step's scene, not a query of the eventual scene.
            if record["kind"] == "scene_query" and record["outcome"] == "answered" and result.get("reply"):
                record["answer"] = result["reply"]
            if attempts > 1:
                record["verdict"] += f"、第 {attempts} 次尝试"
            if record["outcome"] in {"clarification_required", "failed"}:
                record["state"] = "stopped"
                checkpoint_step(ledger, record, report, result, attempts, platform.receipts[receipts_before:])
                records.append(record)
                break
            if record["outcome"] == "plan_ready" and (
                    index < len(all_steps) or getattr(session, "fusion_context", None) is not None):
                # An exported plan is a claim on the arm and on the scene version it
                # was derived from; committing a later step would invalidate the export
                # the user was shown without anything ever running it.  So the walk
                # stops on an unexecuted plan and says which step is waiting.
                record["state"] = "stopped"
                record["stop_reason"] = "plan_not_executed"
                checkpoint_step(ledger, record, report, result, attempts, platform.receipts[receipts_before:])
                records.append(record)
                break
            execution = result.get("execution") or {}
            if index < len(all_steps) and record["outcome"] == "scene_updated" and result.get("executed") \
                    and execution.get("writeback_status") != "committed":
                # The next arm run rebuilds its simulator from the browser document, so a
                # run that reported no executed pose would leave that step acting on a
                # world the previous run supposedly changed.  Stop rather than chain.
                record["state"] = "stopped"
                record["stop_reason"] = "execution_writeback_missing"
                checkpoint_step(ledger, record, report, result, attempts, platform.receipts[receipts_before:])
                records.append(record)
                break
            if (index < len(all_steps) and result.get("executed")
                    and execution.get("holding_object") is not None
                    and not self._can_continue_grasp(session, execution)):
                # An occupied hand without a restorable grasp cannot be
                # reconstructed by starting the next simulator empty-handed.
                record["state"] = "stopped"
                record["stop_reason"] = "arm_still_holding"
                checkpoint_step(ledger, record, report, result, attempts, platform.receipts[receipts_before:])
                records.append(record)
                break
            record["state"] = "completed"
            checkpoint_step(ledger, record, report, result, attempts, platform.receipts[receipts_before:])
            records.append(record)
        for index in range(len(records) + 1, len(all_steps) + 1):
            step = all_steps[index - 1]
            records.append({"step": index, "kind": step.kind.value, "instruction": step.instruction,
                            "state": "not_run", "verdict": "未执行", "attempts": 0,
                            "commits": 0, "executed": False})
            session.pending_step_ledger[index - 1].status = "not_run"
        self.app._save_session(request.sessionID)
        result = self.composite_result(records, results, all_steps)
        if (getattr(session, "fusion_context", {}).get("cd")
                and result.get("scene_commit_status") == "unchanged"):
            # A query or a clarification at the end describes just that
            # step. The turn still published the confirmed prefix. Use the
            # current request's receipts, never a reused ledger entry.
            committed = [r for r in platform.receipts if r.get("status") == "committed"]
            if committed and committed[-1].get("sceneDigest") == digest(session.scene):
                result["scene_commit_status"] = "committed"
        if understanding_evidence is not None:
            metrics = result.setdefault("metrics", {})
            metrics["composite_understanding"] = understanding_evidence
            child_metrics = [item.get("metrics") or {} for item in results]
            for key in ("understanding_calls", "vision_calls", "skill_planning_calls"):
                metrics[key] = sum(item.get(key, 0) for item in child_metrics)
            metrics["understanding_calls"] += 1
            details = list(understanding_evidence.get("model_calls") or [])
            for item in child_metrics:
                details.extend(item.get("model_call_details") or [])
            metrics["model_call_details"] = details
            metrics["model_calls"] = len(details)
        # Persist a compact, versioned audit record for composite turns.  This
        # is deliberately metadata only: dispatch and SceneEditor remain the
        # sources of truth for effects and scene commits.
        from ..contracts.composite_turn import CompositePhase, CompositeTurnRecord
        phases = []
        for index, (record, step) in enumerate(zip(records, all_steps), start=1):
            outcome = record.get("outcome")
            status = ("executed" if record.get("executed") and record.get("state") == "completed"
                      else "committed" if outcome == "scene_updated" and record.get("state") == "completed"
                      else "answered" if outcome == "answered" and record.get("state") == "completed"
                      else "planned" if outcome == "plan_ready"
                      else "failed" if outcome == "failed"
                      else "skipped" if record.get("state") == "not_run"
                      else "pending")
            phases.append(CompositePhase(
                phase_id=f"phase-{index}", kind=step.kind.value, status=status,
                request_id=str(record.get("request_id") or identifier),
                scene_version_before=record.get("scene_version_before"),
                scene_version_after=record.get("scene_version_after"),
                scene_digest_before=record.get("scene_digest_before"),
                scene_digest_after=record.get("scene_digest_after"),
                error_code=(record.get("error") or {}).get("code") if isinstance(record.get("error"), dict) else None,
            ))
        audit = CompositeTurnRecord(turn_id=str(identifier), phases=phases, atomic=False)
        if not hasattr(session, "composite_turn_records"):
            session.composite_turn_records = []
        session.composite_turn_records.append(audit.model_dump(mode="json"))
        self.app._save_session(request.sessionID)
        return result, trajs

    @staticmethod
    def _can_continue_grasp(session, execution):
        if (getattr(session, "fusion_context", None) is None
                or session.sync_state != "synchronized"
                or session.pending_execution_request
                or execution.get("writeback_status") != "committed"
                or execution.get("holding_object") != session.holding_object):
            return False
        from ..session.execution_checkpoint import verified_grasp
        try:
            checkpoint = verified_grasp(session)
        except (KeyError, TypeError, ValueError):
            return False
        return bool(checkpoint and checkpoint["source_request_id"] == execution.get("request_id"))

    @staticmethod
    def _retry_allowed(result):
        """Require trusted no-effect evidence; absent envelopes are not safe."""
        execution = result.get("execution")
        if execution is None:
            return False
        if execution.get("retry_safe") is not True:
            return False
        steps = execution.get("steps") or []
        return (execution.get("observed_effect") == "none" or execution.get("simulation_discarded") is True) and not any(item.get("status") == "success" for item in steps)

    @staticmethod
    def verdict(result):
        outcome = result.get("outcome")
        if outcome == "scene_updated" and result.get("executed"):
            # A run that reported no executed pose wrote nothing back, so claiming the
            # scene now shows the object where the arm left it would be a reading of the
            # report's silence rather than of the world.
            execution = result.get("execution") or {}
            return ("已执行并写回场景" if execution.get("writeback_status") == "committed"
                    else "已执行未报告位姿")
        return {"scene_updated": "场景已更新", "plan_ready": "计划已生成未执行", "answered": "已回答",
                "robot_configured": "平台已配置", "clarification_required": "需要澄清",
                "failed": "未完成"}.get(outcome, outcome or "未完成")

    def composite_result(self, records, results, steps):
        """Collapse the per-step envelopes into the one record the panel renders."""
        result = dict(results[-1]) if results else {
            "outcome": "scene_updated", "executed": any(item.get("executed") for item in records),
            "reply": "已完成步骤已确认，本轮没有需要重放的步骤。"
        }
        outcome = next((state for state in self.COMPOSITE_PRIORITY
                        if any(item["outcome"] == state for item in results)), None)
        if outcome is None:
            outcome = next((state for state in self.COMPOSITE_PRIORITY
                            if any(item["outcome"] == state for item in records)), "answered")
        stopped = next((record for record in records if record["state"] == "stopped"), None)
        if stopped and stopped.get("stop_reason") == "plan_not_executed":
            outcome = "plan_ready"
        done = [record for record in records if record["state"] == "completed"]
        parts = [f"共 {len(steps)} 步，已完成 {len(done)} 步"]
        if done:
            parts.append("：" + "".join(
                f"{self._step_mark(record['step'])}{record['instruction']}（{record.get('answer') or record['verdict']}）"
                for record in done) + "。")
        if stopped is not None:
            index = stopped["step"]
            if stopped.get("stop_reason") == "plan_not_executed":
                wait = "，后续步骤需要机器人空闲后再说" if index < len(steps) else ""
                parts.append(f"第 {index} 步「{stopped['instruction']}」只生成了计划、尚未执行{wait}。")
            elif stopped.get("stop_reason") == "execution_writeback_missing":
                parts.append(f"第 {index} 步「{stopped['instruction']}」执行完成，但控制端没有报告任何"
                             f"物体的新位姿，场景无法据此更新，后续步骤需要机器人重新执行后再说。")
            elif stopped.get("stop_reason") == "arm_still_holding":
                parts.append(f"第 {index} 步「{stopped['instruction']}」执行后夹爪仍持有物体，"
                             f"后续步骤需要机器人先放下手里物体后再说。")
            elif stopped["outcome"] == "clarification_required":
                question = (results[-1].get("clarification_question")
                            or results[-1].get("reply") or stopped["verdict"])
                parts.append(f"第 {index} 步「{stopped['instruction']}」有歧义：{question} "
                             f"该步未执行。")
            else:
                error = (results[-1].get("error") or {})
                retries = (f"，重试 {stopped['attempts'] - 1} 次后仍未成功"
                           if stopped.get("attempts", 1) > 1 else "")
                # The code alone is a log line, not an answer: the control's own Chinese
                # evidence sentence is what tells the person which search failed, so the
                # stopped step quotes it and keeps the code for the diagnostics.
                detail = failure_detail(error.get("message"), error.get("code"),
                                        stopped["verdict"])
                execution = stopped.get("execution") or {}
                completed_commands = any(step.get("status") == "success"
                                         for step in execution.get("steps", []))
                partial_text = ("已完成部分命令，禁止整段重放。" if completed_commands else
                                "没有命令完成；控制端已报告实际状态，不能假定现场未变化或直接重放。")
                effect_text = (partial_text if execution.get("effect") == "partial"
                               else "执行状态待核验。" if execution.get("effect") == "unknown"
                               else "该步未完成。")
                parts.append(f"第 {index} 步「{stopped['instruction']}」未完成：{detail}{retries}，{effect_text}")
            remaining = len(steps) - index
            if remaining > 0:
                parts.append(f" 后续 {remaining} 步未执行。")
        result.update(outcome=outcome, reply="".join(parts),
                      executed=any(bool(item.get("executed")) for item in results))
        paths, artifacts = {}, {}
        for item in results:
            paths.update(item.get("_artifact_paths") or {})
            for entry in item.get("artifacts") or []:
                artifacts[entry["name"]] = entry["url"]
        result["_artifact_paths"] = paths
        result["artifacts"] = [{"name": name, "url": artifacts[name]} for name in artifacts]
        # Artifacts above refer to the newest output of each kind. Keep
        # plan/summary from that same segment when a trailing query or edit
        # has no plan of its own.
        latest_plan = next((item for item in reversed(results) if item.get("plan")), None)
        if latest_plan is not None:
            for key in ("plan", "planSummary"):
                if key in latest_plan:
                    result[key] = latest_plan[key]
        metrics = result.get("metrics")
        metrics = dict(metrics) if isinstance(metrics, dict) else {}
        metrics.update(subtasks=len(steps), steps=records)
        result["metrics"] = metrics
        return result

    def dispatch(self, session, platform, report, identifier, result):
        """Dispatch Atomic 2.0 with a durable ledger; keep 4.1 planning-only.

        Partial/unknown execution remains fenced until Control reconciliation.
        Failed state is discarded only with verified isolated-workspace evidence.
        """
        from ..contracts.commands import CommandFeedback, ExecutionFeedback, parse_commands
        from ..ports.execution import ExecutionOutcome
        if not self.config.execution_enabled:
            # Checked here rather than only where the runner is built: this is the
            # seam that moves the robot, and nothing is pending yet, so refusing
            # costs the session nothing.
            raise ValueError("execution_disabled")
        commands = parse_commands(json.loads(Path(report.artifacts["commands"]).read_text(encoding="utf-8")))
        if commands.schema_version != "2.0":
            result["execution_unavailable_reason"] = "dual_arm_sequence_live_adapter_unavailable"
            result["executed"] = False
            return []
        total = len(commands.commands)

        def progress(steps):
            # The upstream JSONL stream can be empty during initialization.
            # Progress is observation only: it must not interrupt the child or
            # replace its eventual initialization failure with IndexError.
            if steps:
                try:
                    advance("dispatch", detail=f"{len(steps)}/{total}",
                            timeout=self.config.execution_timeout_seconds + 30)
                except Exception as exc:
                    replies.diagnose(getattr(self, "output", None), identifier, "progress", exc)
            self.progress[identifier] = (f"执行中 {len(steps)}/{total} · {steps[-1].skill_name}"
                                         if steps else f"控制端初始化中 0/{total}")

        prior_arm_states = session.arm_states.model_copy(deep=True) if session.arm_states is not None else None
        prior_holding = session.holding_object
        session.mark_dispatched(commands)
        notices = session.edit_notifications
        notice = notices.prepare(commands.request_id)
        commands = commands.model_copy(update={"runtime_context": {
            **(commands.runtime_context or {}), "scene_edited": notice.scene_edited,
            "session_id": report.session_id, "scene_edit_revision": notice.revision}})
        try:
            self.app._save_session(report.session_id)
        except Exception:
            # Nothing has crossed the execution port. Do not call Control if
            # the durable pre-dispatch record cannot be established.
            session.pending_execution_request = None
            session.pending_commands = None
            session.dispatched_requests.discard(commands.request_id)
            notices.requests.pop(commands.request_id, None)
            raise
        control_started = False
        task_timing = self.task_timing.setdefault(identifier, {})
        if "_started" in task_timing and "before_first_dispatch_s" not in task_timing:
            task_timing["before_first_dispatch_s"] = time.perf_counter() - task_timing["_started"]
        try:
            # Ensure an OLS-specific RobotModelRef (including approved
            # collision decomposition hints) is present even for sessions
            # imported before this normalization was introduced.
            from ..session.execution_checkpoint import for_dispatch
            checkpoint = for_dispatch(session)
            supplied = (commands.runtime_context or {}).get('execution_checkpoint')
            if supplied != checkpoint:
                raise ValueError('execution_checkpoint_dispatch_mismatch')
            execution_scene, _ = self.app.robot_assembly.ensure_scene_robot_config(session.scene)
            advance("dispatch", effect="dispatch", control_request=commands.request_id,
                    timeout=self.config.execution_timeout_seconds + 30)
            control_started = True
            outcome = self.execution().run(commands, execution_scene.raw_document(), progress=progress)
            if outcome is None:
                outcome = ExecutionOutcome(ok=False, error_code="execution_dispatch_failed",
                                           detail="控制端未返回执行结果")
        except Exception as exc:
            # A runner that never started still owes the session a feedback row, or
            # the dispatch would stay pending for every later task.
            outcome = ExecutionOutcome(ok=False, error_code="execution_dispatch_failed",
                                       detail=f"{type(exc).__name__}: {exc}", no_effect_verified=not control_started)
        if outcome.received_request_id == commands.request_id:
            notices.acknowledge(commands.request_id)
            # Delivery is independent of validation/publication of the final scene.
            self.app._save_session(report.session_id)
        feedback_started = time.perf_counter()
        self.task_timing.setdefault(identifier, {}).setdefault("control_runs", []).append(outcome.timing)
        reported = {step.command_id for step in outcome.steps}
        success = (outcome.ok and reported == {command.command_id for command in commands.commands}
                   and all(step.status == "success" for step in outcome.steps))
        simulation_discarded = not success and outcome.isolated_workspace_discarded_verified
        discarded = simulation_discarded
        observed_effect = (
            "completed" if success else
            "partial" if (outcome.state_verified or any(step.status == "success" for step in outcome.steps)
                          or outcome.moved or outcome.articulated_joints) else
            "none" if outcome.no_effect_verified else "unknown")
        # Only a fully successful run can create a candidate Scene.  Measured
        # partial state remains in diagnostics, never in the next task's world.
        candidate = self.executed_scene(session.scene, outcome, commands) if success else None
        no_effect = (outcome.no_effect_verified and not outcome.ok and not outcome.steps
                     and not outcome.moved and not outcome.articulated_joints
                     and outcome.holding_object is None and outcome.traj_path is None)
        if success or discarded or no_effect:
            session.apply_execution_feedback(
                ExecutionFeedback(request_id=commands.request_id, status="success" if success else "partial",
                                  holding_object=outcome.holding_object if success else prior_holding,
                                  commands=[CommandFeedback(command_id=step.command_id,
                                                             status="success" if step.status == "success" else "failed")
                                            for step in outcome.steps]),
                confirmed_scene=candidate, feedback_source="external",
                execution_checkpoint=outcome.execution_checkpoint if success else None,
                holding_by_arm=outcome.holding_by_arm if success else None)
        else:
            session.sync_state = "unknown"
            session.execution_reconciliation = {"request_id": commands.request_id,
                "input_scene_digest": digest(session.scene), "control_started": control_started,
                "outcome": outcome.summary, "final_scene_path": outcome.final_scene_path}
        if discarded:
            # Clear the execution transaction, then restore the exact
            # pre-dispatch Brain state. No Gateway write has occurred here.
            session.sync_state = 'synchronized'
            session.arm_states = prior_arm_states
            session.holding_object = prior_holding
            result['scene_commit_status'] = 'unchanged'
        self.app._save_session(report.session_id)
        outcome.timing["apply_feedback_and_commit_s"] = time.perf_counter() - feedback_started
        if candidate is not None:
            # Feedback returns only after the platform commit and snapshot
            # verification. Replace the pre-execution planning report's status;
            # a verified partial execution can also have committed actual state.
            result["scene_commit_status"] = "committed"
        if candidate is None and not any(step.status == "success" for step in outcome.steps) \
                and not outcome.moved and not outcome.articulated_joints \
                and no_effect \
                and digest(platform.read_live(lease_snapshot=False)) == digest(session.scene):
            # Nothing was committed and the browser still shows the planned world, so
            # "synchronized" here is a reading rather than an assumption.
            session.sync_state = "synchronized"
            if no_effect:
                session.arm_states = prior_arm_states
                session.holding_object = prior_holding
        # A failed planning code alone cannot prove no effect: gripper startup
        # or simulation settling may have happened before the first command.
        retry_safe = (not success and no_effect
                      and outcome.error_code in self.RETRYABLE_EXECUTION_CODES
                      and outcome.holding_object is None and session.sync_state == "synchronized"
                      and not outcome.moved and not outcome.articulated_joints)
        operation_commands = {}
        for item in (result.get("metrics") or {}).get("command_operation_map", []):
            operation_commands.setdefault(item["operation_id"], []).append(item["command_id"])
        command_status = {step.command_id: step.status for step in outcome.steps}
        operation_results = []
        for operation_id, ids in operation_commands.items():
            statuses = [command_status.get(cid, "not_run") for cid in ids]
            operation_results.append({"operation_id": operation_id, "command_ids": ids,
                "status": ("completed" if all(status == "success" for status in statuses) else
                           "not_run" if all(status == "not_run" for status in statuses) else "incomplete"),
                "completed_command_ids": [cid for cid in ids if command_status.get(cid) == "success"]})
        result.update(executed=success, outcome="scene_updated" if success else "failed",
                      execution={**outcome.summary,
                                 "operation_results": operation_results,
                                 "request_id": commands.request_id,
                                 "command_ids": [command.command_id for command in commands.commands],
                                 "not_run_command_ids": [command.command_id for command in commands.commands
                                                         if command.command_id not in reported],
                                 "active_joint_object_ids": list(outcome.active_joint_ids),
                                 "final_joint_positions_rad": outcome.articulated_joints,
                                 # ``effect`` describes the committed Brain
                                 # effect. Physical observations from a failed
                                 # run are reported separately and discarded.
                                 "effect": "completed" if success else ("none" if no_effect or discarded else "unknown"),
                                 "observed_effect": observed_effect,
                                 "retry_safe": retry_safe,
                                 "simulation_discarded": simulation_discarded,
                                 "failure_scene_discarded": discarded,
                                 "writeback_status": "committed" if candidate is not None else (
                                     "discarded" if discarded else "none")},
                      reply=(f"已执行 {total} 条命令并写回场景。" if success else
                             f"执行未完成：{failure_detail(outcome.detail, outcome.error_code)}。" +
                             ("本次失败结果未提交，保留执行前场景，可开始下一轮任务。" if discarded else "")))
        if not success:
            result["error"] = {"code": outcome.error_code or "execution_failed",
                               "message": outcome.detail or "控制端未报告成功",
                               "details": {"diagnostic_id": report.request_id}}
        # A discarded simulation must not commit its final Scene, but its
        # recorded trajectory remains useful diagnostic playback. Playback is
        # an identity-checked render overlay, not a Scene writeback.
        return [outcome.traj_path] if outcome.traj_path else []

    @staticmethod
    def executed_scene(scene, outcome, commands):
        """The planned world with each moved object re-stamped at its executed pose.

        Only objects the document itself addressed are written back: a report that
        claims the robot base or a gripper link changed position is not something
        this round can explain, and committing it would rewrite the platform.
        ``SceneManager`` keeps every untouched object byte-for-byte and bumps the
        version by one, which is the shape a ``scene_edit`` commit requires.
        """
        from ..contracts.scene import PatchAction, SceneComponent, ScenePatch, ScenePatchOperation
        from ..scene.scene_manager import SceneManager
        touched = {command.parameters.target for command in commands.commands
                   if isinstance(getattr(command.parameters, "target", None), int)}
        objects = {item.object_id_in_scene: item for item in scene.objects}
        operations = []
        moved = outcome.moved
        if outcome.final_scene is not None:
            if not outcome.state_verified:
                raise ValueError('execution_final_scene_unverified')
            # Upstream final Scene already expresses parent-relative transforms.
            # Do not write world-state poses directly into a parented Scene.
            moved = {}
            for item in outcome.final_scene['objects']:
                object_id = item['object_id_in_scene']
                obj = objects.get(object_id)
                if obj is None:
                    raise ValueError(f'execution_reported_unknown_object: {object_id}')
                before = next((c.properties for c in obj.components if c.component_type == 'Transform'), None)
                after = next((c['properties'] for c in item['components'] if c['component_type'] == 'Transform'), None)
                if before is not None and after is not None and any(
                        before.get(key) != after.get(key) for key in ('position', 'quaternion_xyzw')):
                    moved[object_id] = after
        for object_id, pose in sorted(moved.items()):
            if object_id not in touched and not outcome.state_verified:
                continue
            obj = objects.get(object_id)
            if obj is None:
                raise ValueError(f"execution_reported_unknown_object: {object_id}")
            transform = next((component for component in obj.components
                              if component.component_type == "Transform"), None)
            if transform is None:
                raise ValueError(f"execution_object_without_transform: {object_id}")
            operations.append(ScenePatchOperation(
                action=PatchAction.UPSERT_COMPONENT, object_id_in_scene=object_id,
                component=SceneComponent(component_type="Transform", properties={
                    **transform.properties, "position": list(pose["position"]),
                    "quaternion_xyzw": list(pose["quaternion_xyzw"])})))
        # Articulated passive objects (drawers, doors, etc.) report joint state,
        # not a Transform pose.  Persist only measured state from a successful
        # control run; never infer it from a planned push/pull command.
        for object_id, joints in sorted(outcome.articulated_joints.items()):
            if object_id not in touched and object_id not in outcome.active_joint_ids and not outcome.state_verified:
                continue
            obj = objects.get(object_id)
            if obj is None:
                raise ValueError(f"execution_reported_unknown_object: {object_id}")
            driver = next((component for component in obj.components
                           if component.component_type == "RobotDriver"), None)
            if driver is None or not driver.properties.get("joint_sequence"):
                raise ValueError(f"execution_object_without_articulated_driver: {object_id}")
            from ..contracts.scene import ordered_joint_names
            expected = set(ordered_joint_names(driver.properties["joint_sequence"]))
            if set(joints) - expected:
                raise ValueError(f"execution_reported_unknown_joint: {object_id}")
            import math
            if set(joints) != expected or not all(isinstance(value, (int, float))
                    and not isinstance(value, bool) and math.isfinite(value) for value in joints.values()):
                raise ValueError(f"execution_reported_incomplete_joint_state: {object_id}")
            operations.append(ScenePatchOperation(
                action=PatchAction.UPSERT_COMPONENT, object_id_in_scene=object_id,
                component=SceneComponent(component_type="RobotDriver", properties={
                    **driver.properties,
                    "now_joint_positions_rad": {**driver.properties.get("now_joint_positions_rad", {}),
                                                **{name: float(joints[name]) for name in joints}}})))
        if not operations:
            return None
        return SceneManager(scene).apply_patch(ScenePatch(scene_id=scene.scene_id,
            base_scene_version=scene.scene_version, operations=operations))

    def result(self, report, identifier):
        outcome = {"scene_updated":"scene_updated","answered":"answered","commands_exported":"plan_ready","preview_exported":"plan_ready",
                   "robot_configured":"robot_configured", "session_controlled":"answered"}.get(report.delivery_status, "failed")
        if report.turn_status == "clarification_required" or report.error and report.error.clarification_question:
            outcome = "clarification_required"
        if report.run_status == "failed":
            outcome = "failed"
        result = report.model_dump(mode="json")
        if isinstance(result.get("error"), dict):
            details = result["error"].get("details") or {}
            # Keep caller-useful geometry evidence while retaining the public
            # boundary that excludes raw provider text and filesystem paths.
            geometry_fields = {
                "reason", "candidate_attempts", "spacing_factor", "search_exhaustive",
                "pattern", "operation", "requested_count", "clearance_m", "margin_m",
                "region_min", "region_max", "footprint_min", "footprint_max", "dimensions_m",
                "object_id", "conflict_object_ids", "geometry_source",
            } if result["error"].get("category") == "geometry_layout" else set()
            result["error"]["details"] = {key: value for key, value in details.items() if key in geometry_fields}
            result["error"]["details"]["diagnostic_id"] = report.request_id
        # The public WebEditor envelope exposes a numeric call count.  Keep the
        # detailed trace under a separate key so the browser can render the
        # summary while diagnostics and artifacts retain every call record.
        metrics = result.get("metrics")
        if isinstance(metrics, dict) and isinstance(metrics.get("model_calls"), list):
            metrics["model_call_details"] = metrics["model_calls"]
            metrics["model_calls"] = len(metrics["model_call_details"])
            for call in metrics["model_call_details"]:
                if call.get("error"):
                    call["error"] = f"详见本机诊断 {report.request_id}"
        result.update(taskID=identifier, sessionID=report.session_id, outcome=outcome,
                      executed=bool(report.executed))
        if report.execution_capability == "unsupported" and report.delivery_status == "robot_configured":
            result.update(execution_capability="unsupported", execution_unavailable_reason="platform_execution_unsupported")
            mode_trace = (report.metrics.get("planner_trace") or {}).get("robot_mode") or {}
            if not mode_trace.get("locked"):
                result.update(outcome="scene_updated", failure_class="capability_unsupported")
        if isinstance(result.get("error"), dict) and result["error"].get("code") in _UNSUPPORTED_CAPABILITIES:
            result.update(outcome="failed", failure_class="capability_unsupported", terminal=True)
        result["artifacts"] = [{"name": name, "url": f"/tasks/{identifier}/artifacts/{quote(name)}"}
                               for name in report.artifacts
                               if name in {"scene_config", "scene_patch", "commands", "query_result"}]
        if outcome == "plan_ready":
            result["reply"] = "计划已生成，尚未执行。"
        if outcome == "clarification_required":
            result["clarification_question"] = report.clarification_question
            result["reply"] = (report.clarification_question
                                or (report.error.clarification_question if report.error and report.error.clarification_question else None)
                                or report.reply)
            if not result["reply"] or result["reply"] == "需要澄清任务。":
                result["reply"] = "需要澄清：请说明要操作哪个物体、数量和目标位置，可以补充这些信息吗？"
        if "commands" in report.artifacts:
            commands = json.loads(Path(report.artifacts["commands"]).read_text(encoding="utf-8"))
            result["plan"] = commands
            result["planSummary"] = {"operations":commands.get('operations',[]),
                "skillSequence":[c['skill_name'] for c in commands.get('commands',[])]}
            if commands.get("schema_version") == "4.1":
                groups, arms = {}, {}
                owners = {row["command_id"]: row["operation_id"]
                          for row in report.metrics.get("command_operation_map", [])}
                for command in commands["commands"]:
                    operation = owners.get(command["command_id"], command.get("operation_id"))
                    if operation is not None:
                        groups.setdefault(operation, []).append(command)
                    arms.setdefault(command["arm"], []).append(command["command_id"])
                result["planSummary"] = {
                    "operations": [{"operation_id": key, "arm": values[0]["arm"], "commands": values}
                                   for key, values in groups.items()],
                    "per_arm_sequences": arms,
                    "ordering": "per_arm_and_explicit_dependencies_only"}

        # Internal artifact paths are kept only in the database, never returned.
        result["_artifact_paths"] = report.artifacts
        return result

    @staticmethod
    def mode_state(session):
        return {"robot_mode_lock": session.robot_mode_lock.model_dump(mode="json") if session.robot_mode_lock else None,
                "deployment_candidate": session.robot_setup.model_dump(mode="json") if session.robot_setup else None,
                "profile_id": session.robot_setup.profile_id if session.robot_setup else None,
                "robot_setup_revision": session.robot_setup_revision,
                "first_robot_mode_turn_id": session.first_robot_mode_turn_id,
                "session_turn_index": session.session_turn_index,
                "mode_migration_diagnostics": session.mode_migration_diagnostics,
                "prompt_route": session.robot_mode_lock.prompt_route if session.robot_mode_lock and session.robot_mode_lock.locked else None}

    def planning_capabilities(self):
        from ..planning.dual_v4_planner import require_v4_contract
        contract = self.app.pipeline.control_skill_contract
        try:
            contract = require_v4_contract(contract)
            ready, reason = True, None
        except ValueError:
            ready, reason = False, "control_planning_contract_missing_or_unsupported"
        executable = self._probe_control()["control_status"] == "ready"
        native = executable and (Path(self.config.execution_control_root) / "demo/dual_arm.py").is_file()
        return {"planning_protocols": ["2.0"] + (["4.1"] if ready else []),
                "execution_protocols": ["2.0"] if executable else [],
                "dual_planning_ready": native or ready, "dual_execution_ready": native,
                "skill_contract_revision": contract.revision if ready else None,
                "dual_planning_reason": None if native else reason,
                "dual_execution_reason": None if native else "dual_arm_sequence_live_adapter_unavailable"}

    def health(self):
        status = {"service":"ready","protocol":PROTOCOL_VERSION,"executed":False,
            "qwen":"unavailable","browser":"not_bound","assets":"unconfigured",
            "capabilities":{"control":"unavailable","segmentation":False,"active_browser_limit":1,
                "requires_open_browser":True,"gateway_protocol":PROTOCOL_VERSION,"commands":["2.0"]}}
        status.update(self.planning_capabilities())
        status["control_source"] = "Auto_Robot_demo"
        status["arm_modes"] = ["single_arm", "dual_arm"] if status["dual_execution_ready"] else ["single_arm"]
        status["ols_catalog_revision"] = self.app.pipeline.asset_catalog.revision if self.app.pipeline.asset_catalog else None
        # Expose the same profile availability that the planner advertises.
        # Calling catalog() without the registry makes every arm look
        # unregistered even though the single-arm control path supports the
        # OLS assets (ur5/ur10/nero/piper).
        status["switchable_assets"] = self.app.robot_assembly.catalog(
            self.app.registered_profile_ids)
        status["registered_profiles"] = sorted(self.app.registered_profile_ids)
        status["browser_id"] = None
        status["tasks"] = {"active_task_id": None, "queued": self.queue.qsize()}
        # §5.3: the Gateway waits three seconds for this reading, so the legs must not queue behind
        # one another -- four sequential one-second caps would already overrun it, and the editor
        # leg alone can stretch that far, which would make a ready service read as unreachable.
        active = next((s for s in self.tasks.sessions() if s["active"]), None)
        if active:
            status["browser_id"] = active["browser"]
        legs = {"planner": self._probe_model, "catalog": self._probe_assets, "control": self._probe_control}
        router = getattr(getattr(self.app, "provider", None), "fusion_router", None)
        if router is not None:
            legs["router"] = lambda: self._probe_decision(router)
        if active:
            legs["browser"] = lambda: self._probe_browser(active["browser"])
        jobs = []
        for name, leg in legs.items():
            try:
                jobs.append(self.probes.start(name, leg, identity=active["browser"] if name == "browser" else None))
            except TimeoutError:
                status["service"] = "degraded"
        done, pending = wait(jobs, timeout=2.)
        if pending:
            status["service"] = "degraded"
        for future in done:
            try:
                status.update(future.result())
            except Exception as exc:
                replies.diagnose(self.output, 0, "health_leg", exc)
                status["service"] = "degraded"
        # Keep the public capability shape stable: probe results are flattened
        # internally, then control readiness is placed under capabilities rather
        # than accidentally becoming a second top-level ``control`` field.
        if "control_status" in status:
            status["capabilities"]["control"] = status.pop("control_status")
        with self.tasks.lock:
            active_task = self.tasks.db.execute(
                "SELECT id FROM tasks WHERE terminal=0 ORDER BY id LIMIT 1").fetchone()
        if active_task:
            status["tasks"]["active_task_id"] = active_task[0]
        return status

    def _probe_control(self):
        """Report configured single-arm Control availability without executing it.

        The actual controller remains the final authority for IK, collision and
        runtime feasibility.  This probe only prevents a configured executable
        from being reported as a permanently unavailable capability.
        """
        if not self.config.execution_enabled:
            return {"control_status": "unavailable", "control_reason": "execution_disabled"}
        required = {
            "python": self.config.execution_python,
            "control_root": self.config.execution_control_root,
            "library": self.config.execution_library,
            "link_root": self.config.execution_link_root,
        }
        missing = [name for name, value in required.items()
                   if not value or not Path(value).exists()]
        if missing:
            return {"control_status": "unavailable", "control_reason": "missing_runtime_paths:" + ",".join(missing)}
        return {"control_status": "ready", "control_reason": "configured_scene_arms"}

    def _probe_decision(self, router):
        """Read the isolated classifier's advertised identity, without sending a prompt."""
        try:
            response = self.probe_client.get(router.url + "/models")
            response.raise_for_status()
            found = any(m.get("id") == router.name for m in response.json()["data"])
            state = "ready" if found else "model_not_found"
        except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
            state = "unavailable"
        info = {"model": router.name, "status": state}
        if head := getattr(router, "readout", None):
            info.update(mode="readout", readout_sha256=head.sha)
        return {"decision_router": info}

    def _probe_model(self):
        client = self.probe_client
        try:
            response = client.get(self.config.base_url.rstrip("/") + "/models")
            response.raise_for_status()
            return {"qwen": "ready" if any(m["id"] == self.config.model for m in response.json()["data"]) else "model_not_found"}
        except Exception:
            return {"qwen": "unavailable"}

    def _probe_assets(self):
        if not self.config.asset_library_root:
            return {}
        cached = self.assets_check
        if cached is not None and time.monotonic() - cached[0] < self.ASSET_CHECK_TTL_SECONDS:
            return cached[1]
        # A catalog walk costs seconds, and the page-load reading is the one that meets it cold: the
        # Gateway is waiting three seconds for this route while the browser is still attaching. So a
        # verdict that has only aged past its TTL still answers, and the refresh runs on its own
        # thread -- the worst this leg can now do is report the library as of TTL ago, never make the
        # reading wait for it.
        if cached is not None:
            self.schedule_asset_refresh()
            return cached[1]
        # The first catalog walk is started by aiohttp's startup hook.  Do not run it inline here:
        # check_ols visits every model, robot and scene and can outlive the Gateway's three-second
        # health deadline.  A cold probe is explicitly transitional until that background refresh
        # publishes its verdict; callers retry the same health endpoint and never wait on the walk.
        self.schedule_asset_refresh()
        return {"assets": "checking", "asset_detail": {"matched": False, "status": "checking"}}

    def schedule_asset_refresh(self):
        if not self.config.asset_library_root:
            return
        with self.assets_lock:
            if self.assets_refreshing:
                return
            self.assets_refreshing = True

        def refresh():
            try:
                self.assets_check = (time.monotonic(), self._asset_verdict())
            except Exception as exc:
                replies.diagnose(self.output, 0, "asset_refresh", exc)
                self.assets_check = (time.monotonic(), {"assets": "unavailable"})
            finally:
                with self.assets_lock:
                    self.assets_refreshing = False

        threading.Thread(target=refresh, daemon=True).start()

    def _asset_verdict(self):
        client = self.catalog_client
        try:
            # Refresh the local read-only adapter before publishing health.  A
            # successful refresh changes the catalog revision used on the next
            # task-understanding turn; a failed/stale refresh is never hidden
            # by the old in-memory catalog.
            refreshed = self.app.refresh_assets()
            detail = check_ols(client, self.ols_url, self.config.asset_library_root)
            detail["catalog_revision"] = self.app.pipeline.asset_catalog.revision \
                if self.app.pipeline.asset_catalog is not None else None
            detail["catalog_refreshed"] = refreshed
            return {"assets": "ok" if detail.get("matched") else detail, "asset_detail": detail}
        except Exception as exc:
            replies.diagnose(self.output, 0, "asset_probe", exc)
            info = {"matched": False, "error": "asset_catalog_unavailable"}
            return {"assets": info, "asset_detail": info}

    def _probe_browser(self, browser_id):
        # The Gateway answers these two reads through the browser, so this is the leg a busy editor
        # can stretch. A health check must not be able to wait on a task: it shares the short-timeout
        # client and never outlives the Gateway's three-second reading of this route.
        client = self.probe_client
        try:
            gateway = GatewayScenePlatformAdapter(self.gateway_url, browser_id, client=client)
            gateway.capabilities()
            gateway.read_live()
            return {"browser": "bound"}
        except Exception:
            return {"browser": "not_bound"}

    @timed("web.playback_upload", component="brain.web")
    def play(self, identifier, trajs):
        """Send the recorded clips to the browser, lease already released.

        Playback is not task evidence.  A browser that is closed by then, or a
        gateway that rejects the body, is written to the run directory and
        otherwise ignored. The task's terminal state is already stored; failed
        simulations may retain their pre-execution Scene and still publish a
        diagnostic clip without committing its final pose.
        """
        if not trajs:
            return
        record = self.tasks.get(identifier)
        detail = {"taskID": identifier, "trajs": [str(path) for path in trajs]}
        try:
            session = self._bind(record["session"])
            result = record.get("result") or {}
            expected = {key: result.get(key) for key in
                        ("scene_id", "scene_version", "scene_sub_version", "sceneDigest")}
            if any(value is None for value in expected.values()):
                raise ValueError("trajectory_result_identity_missing")
            trace_args = {"task_id": identifier} if isinstance(session.platform, GatewayScenePlatformAdapter) else {}
            reply = session.platform.push_trajs(
                trajs, request_id=result.get("request_id"), expected_identity=expected, **trace_args)
            detail["reply"] = reply
        except (httpx.HTTPError, ValueError, OSError) as exc:
            detail.update(accepted=False, error=f"{type(exc).__name__}: {exc}")
        else:
            detail["accepted"] = reply.get("ok", True) is not False
        durable_json(self.output / record["session"] / "traj_playback" / f"{identifier}.json", detail)

    async def work(self):
        await self.supervisor.run()

    def admit(self, value):
        if self.supervisor.stopping or not self.supervisor.storage_ok or self.supervisor.pending_writes:
            if existing := self.tasks.matching_request(value):
                return existing
            raise RuntimeError("service_storage_unavailable")
        record, fresh = self.tasks.submit(value, turn_locale=True, enqueue=True,
                                          capacity=self.config.reliability.queue_limit)
        if fresh:
            trace = current_trace()
            if trace is not None:
                trace.deferred = True
                self.perf_pending[record["id"]] = (trace, stamp())
            self.task_timing[record["id"]] = {"enqueued": time.perf_counter()}
            self.supervisor.offer(record["id"])
        return record


def create_http_app(service):
    locale_key = web.RequestKey("brain.locale", str) if hasattr(web, "RequestKey") else "locale"

    @web.middleware
    async def errors(request, handler):
        try:
            if urlsplit('http://' + request.host).hostname not in {'127.0.0.1', 'localhost', '::1'}:
                raise ValueError('loopback_host_required')
            # Only an explicitly configured private instance uses the graph.
            # The ordinary R1/Gateway profile and /health are unaffected.
            worlds = getattr(service, "worlds", None)
            if (worlds and worlds.private_api and request.path != "/health" and not request.path.startswith("/worlds/")
                    and not worlds.brain_auth(request.headers.get("Authorization", ""))):
                raise web.HTTPUnauthorized()
            if request.method == "POST":
                preferred = request.headers.get("Accept-Language", "").split(",", 1)[0]
                if preferred.strip().lower().startswith("en"):
                    request[locale_key] = "en-US"
                if request.content_type != "application/json":
                    raise ValueError("application_json_required")
                if request.headers.get("Origin") not in {None, service.gateway_url}:
                    raise ValueError("origin_not_allowed")
                # Bound the entire upload, including a peer sending bytes
                # forever. aiohttp caches this buffer for request.json().
                try:
                    await asyncio.wait_for(request.read(), service.config.reliability.request_timeout)
                except TimeoutError:
                    failure = replies.submit_error("request_timeout", request.get(locale_key, "zh-CN"), 408)
                    response = web.json_response({"error": failure}, status=408)
                    response.force_close()
                    return response
            return await handler(request)
        except Exception as exc:
            if isinstance(exc, web.HTTPException) and not isinstance(exc, web.HTTPRequestEntityTooLarge):
                raise
            code = replies.exception_code(exc)
            if isinstance(exc, web.HTTPRequestEntityTooLarge):
                code = "invalid_request"
            if isinstance(exc, RuntimeError) and str(exc) == "service_storage_unavailable":
                code = "service_storage_unavailable"
            if code in {"task_not_found", "session_not_found", "artifact_not_found"}:
                status = 404
            elif code == "queue_full":
                status = 429
            elif code in {"service_storage_unavailable", "brain_internal_failure"}:
                status = 503
                replies.diagnose(service.output, 0, "http", exc)
            elif code in _UNSUPPORTED_CAPABILITIES or code == "robot_joint_inventory_missing":
                status = 422
            elif code in {"task_busy", "idempotency_conflict", "session_browser_not_active",
                          "session_reconciliation_required"}:
                status = 409
            else:
                status = 400
            payload = {"error": replies.submit_error(code, request.get(locale_key, "zh-CN"), status)}
            if code in _UNSUPPORTED_CAPABILITIES:
                # A scene may be perfectly valid for display while the
                # current Brain profile cannot plan or execute robot tasks.
                # Keep the precise legacy error code, but expose the stable
                # capability classification to WebEditor and batch clients.
                # The WebEditor contract names five outcomes, so the refusal is
                # a failed task carrying failure_class, never a sixth one.
                payload.update({"outcome": "failed", "failure_class": "capability_unsupported",
                                "executed": False, "terminal": True})
            return web.json_response(payload, status=status)

    @web.middleware
    async def performance(request, handler):
        if request.path != "/startTask":
            return await handler(request)
        with trace_scope():
            return await handler(request)

    app = web.Application(middlewares=[errors, performance], client_max_size=100 * 1024 * 1024)

    if getattr(service, "worlds", None) and service.worlds.private_api:
        from ..world.api import register
        register(app, service)

    def task_id(request):
        value = request.query.get("taskID", request.match_info.get("taskID", ""))
        if not value.isascii() or not value.isdigit() or not 0 < int(value) <= 2**53-1:
            raise ValueError("invalid_task_id")
        return int(value)

    @timed("web.accept", component="brain.web")
    async def start(request):
        payload = await request.json()
        mode = None
        if isinstance(payload, dict):
            from ..response_language import turn_language
            text = payload.get("command")
            request[locale_key] = turn_language(text if isinstance(text, str) else "",
                                                 payload.get("language", request.get(locale_key, "zh-CN")))
        if isinstance(payload, dict) and isinstance(payload.get("sessionID"), str):
            mode = service.tasks.binding(payload["sessionID"])["runtime_mode"]
            if payload.get("runtime_mode") not in (None, mode):
                raise ValueError("runtime_mode_requires_new_session")
            if mode == "real":
                from .protocol import PhotoTask, WorldPhotoTask
                schema = WorldPhotoTask if getattr(service, "worlds", None) else PhotoTask
                task = schema.model_validate(payload)
                async with service.mutex:
                    binding = service.tasks.binding(task.sessionID)
                    if binding["browser"] != task.browserID:
                        raise ValueError("session_browser_not_active")
                    # submit() returns a matching receipt before its active
                    # check. A different key still requires the active session.
                    record = service.admit(task)
                    return web.json_response(dict(taskID=record["id"], state=record["state"],
                                                  terminal=record["terminal"], code=0))
            if mode == "sim_vision" and payload.get("change_kind") == "platform_rebind":
                raise ValueError("runtime_input_mismatch")
        if not isinstance(payload, dict) or not {"sessionID", "clientRequestID", "browserID", "sceneDigest"} <= payload.keys():
            raise ValueError("session_context_required: create/restore an explicit session first")
        value = StartTask.model_validate(payload)
        if (value.graph_only or value.scene_generation is not None) and (mode != "sim_vision" or not getattr(service, "worlds", None)):
            raise ValueError("runtime_input_mismatch")
        if value.change_kind == "platform_rebind":
            service.config.release_policy.deny_dynamic_platform()
        parsed = validate_web_scene(value.scene)
        if digest(value.scene) != value.sceneDigest:
            raise ValueError("task_scene_digest_or_command_invalid")
        if value.scene_id is not None and value.scene_id != parsed.scene_id:
            raise ValueError("task_scene_identity_invalid")
        if value.scene_version is not None and value.scene_version != parsed.scene_version:
            raise ValueError("task_scene_identity_invalid")
        if value.scene_sub_version != parsed.scene_sub_version:
            raise ValueError("task_scene_identity_invalid")
        async with service.mutex:
            # Reject unsupported platforms before creating a task or acquiring the browser lease.
            # The worker repeats these checks against the live scene; this side-effect-free pass
            # prevents an invalid/empty scene from leaving the editor in agent_owned.
            binding = service.tasks.binding(value.sessionID)
            if binding["browser"] != value.browserID:
                raise ValueError("session_browser_not_active")
            # A committed request legitimately contains the pre-commit Scene
            # (including a first-turn empty Scene). Return its existing receipt
            # before checking that snapshot against the now-current Scene.
            # Binding and exact payload fingerprint still gate this read.
            existing = service.tasks.matching_request(value)
            if existing is not None:
                return web.json_response({"taskID": existing["id"], "state": existing["state"],
                                          "terminal": existing["terminal"], "code": 0})
            if not binding["active"]:
                raise ValueError("session_browser_not_active")
            if binding["uncertain"]:
                raise ValueError("session_reconciliation_required")
            session = service._bind(value.sessionID)
            service.validate_scene(value.scene, session)
            record = service.admit(value)
            return web.json_response({"taskID":record["id"],"state":record["state"],
                                      "terminal":record["terminal"],"code":0})

    async def state(request):
        record = service.tasks.status(task_id(request))
        from ..response_language import state_text
        return web.json_response({"taskID":record["id"], **state_text(record["state"], record["response_language"]), "state":record["state"],"terminal":bool(record["terminal"]),
                                  "state_detail":progress_text(record, service.config.reliability)})

    async def failure(request):
        record = service.tasks.get(task_id(request))
        result = record["result"] or {}
        return web.json_response({"taskID":record["id"],"terminal":record["terminal"],
            "failureReason":replies.render(result, record["response_language"])["reply"]
                if record["terminal"] and result.get("outcome") == "failed" else None})

    async def result(request):
        record = service.tasks.get(task_id(request))
        value = record["result"]
        if value:
            value = {**service.runtime_info(record["session"]), **value}
            if "response_language" not in value:
                from ..response_language import localize_public
                try:
                    localize_public(value, record["response_language"])
                except (KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
                    # A damaged optional step/translation cannot invalidate
                    # an already published task or trigger a second action.
                    replies.diagnose(service.output, record["id"], "legacy_locale", exc)
                    value.pop("reply", None)
            # Auditable upgrade for the old worker: its HTTPStatusError at acquireSceneLease
            # occurs before all writes. A lost grant is still possible; Gateway must fence and
            # inspect its own lease before recovery. Never infer a commit outcome this way.
            error = value.get("error") if isinstance(value.get("error"), dict) else {}
            if ("recovery_context" not in value and record["terminal"] and value.get("outcome") == "failed"
                    and isinstance(error.get("code"), str) and isinstance(error.get("message"), str)
                    and error["code"].startswith(("Server error '503", "Client error '409"))
                    and f"for url '{service.gateway_url}/acquireSceneLease'" in error["message"]):
                value["recovery_context"] = {"lease_state": "unknown", "write_attempted": False,
                                             "transactionID": None, "source": "legacy_acquire_failure"}
            value = replies.render(value, record["response_language"])
            names = value.get("_artifact_paths", value.get("artifacts", {}))
            if isinstance(names, dict):
                value["artifacts"] = [{"name": name, "url": f"/tasks/{record['id']}/artifacts/{quote(name)}"}
                                      for name in names if name in {"scene_config", "scene_patch", "commands", "sequence_handoff", "query_result", "debug", "preview", "manifest", "objects", "numbered", "placements", "rgb", "handoff", "review", "order"}]
        return web.json_response({**replies.public_view(value),
                                 "taskID":record['id'],"sessionID":record['session']} if value else
                                 {"taskID":record["id"],"state":record["state"],"terminal":record["terminal"],
                                  "executed":False}, status=200 if value else 202)

    async def sessions(request):
        if request.method == "GET":
            browser_id = request.query.get("browser_id")
            sessions = service.tasks.sessions()
            if browser_id:
                sessions = [s for s in sessions if s["browser"] == browser_id]
            for item in sessions:
                if not service.supervisor.spec and item["id"] in service.app.sessions:
                    session = service.app.sessions[item["id"]]
                    item.update(service.mode_state(session))
                    item["session_phase"] = getattr(session, "session_phase", "setup")
                    item["camera_id"] = getattr(session, "camera_id", None)
                    item["robot_asset"] = getattr(session, "robot_asset", None)
                    item["gripper_asset"] = getattr(session, "gripper_asset", None)
                    item["camera_asset"] = getattr(session, "camera_asset", None)
                    item["execution_capability"] = getattr(session, "execution_capability", "unknown")
                    item["prefer_auto_resolve"] = getattr(session, "prefer_auto_resolve", False)
                else:
                    # Read the durable candidate/decision without adopting a
                    # scene or changing the currently active browser binding.
                    try:
                        checkpoint = service.app.store.load(item["id"])
                    except (ValueError, OSError) as exc:
                        replies.diagnose(service.output, 0, "session_snapshot", exc)
                        item.update(session_phase="reconciliation_required", checkpoint_available=False)
                        continue
                    if checkpoint is not None:
                        item.update(service.mode_state(checkpoint))
                        item["session_phase"] = checkpoint.session_phase
                        item["camera_id"] = checkpoint.camera_id
                        for name in ("robot_asset", "gripper_asset", "camera_asset", "execution_capability"):
                            item[name] = getattr(checkpoint, name, None)
                    else:
                        item.update(robot_mode_lock=None, deployment_candidate=None,
                            first_robot_mode_turn_id=None, robot_setup_revision=0, prompt_route=None,
                            profile_id=None, session_turn_index=0)
                        item["session_phase"] = "setup"
                        item["camera_id"] = service.camera_bindings.get(item["id"])
            return web.json_response({"sessions":sessions})
        value = SessionRequest.model_validate(await request.json())
        async with service.mutex:
            return web.json_response(service.activate(value))

    async def session_state(request):
        browser_id = request.query.get("browser_id")
        if not browser_id:
            raise ValueError("session_context_required")
        values = [s for s in service.tasks.sessions() if s["browser"] == browser_id and s["active"]]
        if not values:
            raise ValueError("session_not_found")
        item = values[0]
        previous_binding = service.binding
        try:
            session = service._bind(item["id"])
        finally:
            service.binding = previous_binding
        scene = getattr(session, "scene", None)
        return web.json_response({
            "sessionID": item["id"], "browser_id": browser_id,
            **service.runtime_info(item["id"]),
            "session_phase": getattr(session, "session_phase", "setup"),
            "lease": bool(getattr(session.platform, "lease", None)),
            "quarantine": bool(item["uncertain"]),
            "scene_id": scene.scene_id if scene else None,
            "scene_version": scene.scene_version if scene else None,
            "scene_sub_version": scene.scene_sub_version if scene else None,
            "sceneDigest": digest(scene) if scene else None,
            "robot_asset": getattr(session, "robot_asset", None),
            "gripper_asset": getattr(session, "gripper_asset", None),
            "camera_asset": getattr(session, "camera_asset", None),
            "profile_id": session.robot_setup.profile_id if getattr(session, "robot_setup", None) else None,
            "robot_mode_lock": session.robot_mode_lock.model_dump(mode="json") if session.robot_mode_lock else None,
            "session_turn_index": session.session_turn_index,
            **service.mode_state(session),
            "execution_capability": getattr(session, "execution_capability", "unknown"),
            "prefer_auto_resolve": getattr(session, "prefer_auto_resolve", False),
            "platform_rebind_revision": getattr(session, "platform_rebind_revision", 0),
        })

    async def artifact(request):
        record = service.tasks.get(task_id(request))
        value = record["result"] or {}
        name = request.match_info["name"]
        if name not in {"scene_config","scene_patch","commands","sequence_handoff","query_result","debug","preview","manifest","objects","numbered","placements","rgb","handoff","review","order"}:
            raise ValueError("artifact_not_found")
        target = value.get("_artifact_paths",{}).get(name)
        if not target:
            raise ValueError("artifact_not_found")
        path = Path(target).resolve()
        # Composite envelopes may retain a scene patch from an earlier child
        # while request_id names the last (possibly rejected) child. Authorize
        # only the recorded children of THIS task, not every request in session.
        if not task_artifact_is_scoped(path, service.output / record["session"], value):
            raise ValueError("artifact_not_found")
        if name == "debug":
            if not path.is_dir():
                raise ValueError("artifact_not_found")
            bundle = {}
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                if child.name not in _DEBUG_FILES or not child.is_file():
                    continue
                if child.suffix == ".json":
                    try:
                        bundle[child.stem] = json.loads(child.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        bundle[child.stem] = {"unreadable": True}
                elif child.suffix == ".txt":
                    try:
                        bundle[child.stem] = child.read_text(encoding="utf-8")
                    except OSError:
                        bundle[child.stem] = {"unreadable": True}
            if not bundle:
                raise ValueError("artifact_not_found")
            return web.json_response({"taskID": record["id"], "files": bundle})
        if not path.is_file():
            raise ValueError("artifact_not_found")
        return web.FileResponse(path, headers={"Content-Disposition":f'attachment; filename="{name}{path.suffix}"'})

    async def health(request):
        try:
            check = service.probes.start("health", service.health)
            status = dict(await asyncio.wait_for(asyncio.wrap_future(check), timeout=2.4))
        except Exception:
            status = {"service": "degraded", "protocol": PROTOCOL_VERSION, "executed": False}
        status["supervision"] = service.supervisor.health()
        if (not status["supervision"]["workers"] or
                status["supervision"]["storage"] != "ok"):
            status["service"] = "degraded"
        return web.json_response(status)

    async def brain_capabilities(request):
        runtime = service.runtime_info(request.query.get("sessionID"))
        runtime["quick_command_execution_enabled"] = bool(
            runtime["runtime_mode"] != "real" and service.config.execution_enabled
            and not (getattr(service, "worlds", None) and service.worlds.private_api and runtime["runtime_mode"] == "sim_vision")
            and service.config.asset_library_root)
        if runtime["operation_only"]:
            worlds = getattr(service, "worlds", None)
            if worlds:
                runtime.update(graph_first=worlds.config.graph_first,
                               graph_scope=("session" if not worlds.private_api else
                                            "scene_session" if runtime["runtime_mode"]=="sim_vision" else "workspace"),
                               world_api=worlds.private_api,
                               placement_callback=worlds.private_api and not worlds.config.graph_first)
            from ..v4.catalog import TaskSkillCatalog
            return web.json_response({
                "protocol": PROTOCOL_VERSION, **runtime,
                "runtime_modes": ["sim_truth", "sim_vision", "real"],
                "planning_protocols": [TaskSkillCatalog.version],
                "execution_protocols": [], "dual_execution_ready": False,
                "capabilities": ["rgb_observation", "task_skill_preview", "placement_2d_preview"] +
                    (["world_graph", "world_task/1"] if getattr(service, "worlds", None) else []),
            })
        return web.json_response({
            "protocol": PROTOCOL_VERSION,
            "runtime_modes": ["sim_truth", "sim_vision", "real"],
            **service.planning_capabilities(),
            **runtime,
            "ols_catalog_revision": service.app.pipeline.asset_catalog.revision if service.app.pipeline.asset_catalog else None,
            "switchable_assets": service.app.robot_assembly.catalog(
                service.app.registered_profile_ids),
            "registered_profiles": sorted(service.app.registered_profile_ids),
            "release_policy": service.config.release_policy.model_dump(mode="json"),
            "capabilities": ["atomic_commit", "sub_versioned_scene_identity", "initial_platform_binding",
                              "setup_only_local_edits", "bound_browser", "task_edit_lock",
                              "canonical_scene", "agent_owned_phase", "uncertain_recovery"],
        })

    app.router.add_post("/startTask", start)
    app.router.add_get("/queryTaskState", state)
    app.router.add_get("/queryTaskFailureReason", failure)
    app.router.add_get("/queryTaskResult", result)
    app.router.add_get("/sessions", sessions)
    app.router.add_post("/sessions", sessions)
    app.router.add_get("/sessionState", session_state)
    app.router.add_get("/tasks/{taskID}/artifacts/{name}", artifact)
    app.router.add_get("/health", health)
    app.router.add_get("/brainCapabilities", brain_capabilities)

    async def allocate_object_id(request):
        count = int(request.query.get("count", "1"))
        if count < 1 or count > 10000:
            raise ValueError("gateway_object_allocator_invalid")
        browser_id = request.query.get("browserID") or request.query.get("browser_id")
        if not browser_id:
            raise ValueError("session_context_required")
        sessions = [item for item in service.tasks.sessions()
                    if item["active"] and item["browser"] == browser_id]
        if len(sessions) != 1:
            raise ValueError("session_browser_not_active")
        binding = sessions[0]
        if binding["uncertain"]:
            raise ValueError("session_reconciliation_required")
        # Brain's local allocator is monotonic; Gateway remains the final
        # authority in the real deployment and may return a larger range.
        session = service.app.get_session(binding["id"])
        start = max(session.next_scene_object_id, 0)
        if start + count > 2**32 - 1:
            raise ValueError("object_id_space_exhausted")
        session.next_scene_object_id = start + count
        return web.json_response({"object_ids": list(range(start, start + count)),
                                  "next_object_id": session.next_scene_object_id})

    resolving = set()

    async def resolve_uncertain(request):
        payload = await request.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("sessionID"), str):
            raise ValueError("session_context_required")
        sid = payload["sessionID"]
        # The durable uncertain flag prevents new actions in this session.
        # Do not hold the global admission lock across Gateway network I/O.
        if sid in resolving:
            return web.json_response({"state": "kept_locked", "sessionID": sid,
                                      "reason": "recovery_in_progress"})
        resolving.add(sid)
        try:
            return await reconcile_session(payload)
        finally:
            resolving.discard(sid)

    async def reconcile_session(payload):
        browser_id = payload.get("browserID")
        session_id = payload.get("sessionID")
        if not browser_id or not session_id:
            raise ValueError("session_context_required")
        transaction_id = payload.get("transactionID")
        resolution = payload.get("resolution", "resume")
        if transaction_id is not None and (not isinstance(transaction_id, str) or not transaction_id.strip()):
            raise ValueError("transaction_id_invalid")
        if not isinstance(resolution, str) or resolution not in {"resume", "new_session"}:
            raise ValueError("resolution_invalid")
        binding = service.tasks.binding(session_id)
        if binding["browser"] != browser_id or not binding["uncertain"]:
            return web.json_response({"state":"kept_locked","sessionID":session_id,
                                      "transactionID":transaction_id,
                                      "resolution":resolution,
                                      "reason":"uncertain_evidence_missing"})
        # A restarted service has no in-memory platform binding yet. Restore
        # this verified session before asking the Gateway for recovery evidence.
        previous_binding = service.binding
        try:
            session = service._bind(session_id)
        finally:
            service.binding = previous_binding
        rows = service.tasks.db.execute("SELECT id,terminal FROM tasks WHERE session=? ORDER BY id DESC", (session_id,)).fetchall()
        if not rows or any(not row["terminal"] for row in rows):
            return web.json_response({"state":"kept_locked","sessionID":session_id,
                                      "reason":"recovery_task_not_terminal"})
        identifier = rows[0]["id"]
        record = service.tasks.get(identifier)
        result = record["result"] or {}
        pending = session.pending_execution_request
        known_tx = (result.get("recovery_context") or {}).get("transactionID")
        stored_tx = record.get("transaction_id")
        if ((known_tx and stored_tx and stored_tx != known_tx)
                or transaction_id is not None and transaction_id != (stored_tx or known_tx)):
            return web.json_response({"state": "kept_locked", "sessionID": session_id,
                                      "reason": "recovery_transaction_mismatch"})
        transaction_id = stored_tx or known_tx
        if (pending is None and (result.get("execution") or {}).get("effect") == "unknown"):
            raise ValueError("control_reconciliation_required")
        if session.recovery_context is not None:
            raise ValueError("control_reconciliation_required")
        if pending is not None or session.execution_reconciliation is not None:
            from ..adapters.subprocess_execution import SubprocessExecutionAdapter
            runner = service.execution()
            ledger = session.execution_reconciliation or {}
            recovery_context = result.get("recovery_context") or {}
            if not (pending and session.scene is not None and not session.pending_step_ledger
                    and ledger.get("control_started") is True
                    and pending == ledger.get("request_id") == (result.get("execution") or {}).get("request_id")
                    and ledger.get("input_scene_digest") == digest(session.scene)
                    and (session.pending_commands or {}).get("request_id") == pending
                    and result.get("outcome") == "failed" and recovery_context.get("write_attempted") is False
                    and not (transaction_id or recovery_context.get("transactionID"))
                    and isinstance(runner, SubprocessExecutionAdapter)
                    and runner.has_failed_simulation_snapshot(pending, ledger["input_scene_digest"])):
                raise ValueError("control_reconciliation_required")
        expected_scene = session.scene or service.validate_scene(record["payload"]["scene"], session)
        initial_digest = digest(expected_scene)
        limit = service.config.reliability.reconciliation_timeout
        # The gateway itself fences the old task and reads the live target session. Neither
        # a caller-supplied receipt nor a boolean assertion can authorize this transition.
        def verify():
            manager = recovery.interrupted_edit(service, session, record, expected_scene)
            expected_digest = digest(manager.scene) if manager else initial_digest
            with httpx.Client(timeout=limit, trust_env=False) as client:
                response = client.post(service.gateway_url + "/resolveUncertain", json={
                    "sessionID": session_id, "browserID": browser_id, "taskID": identifier,
                    "transactionID": transaction_id, "expected_digest": expected_digest, "resolution": resolution})
                response.raise_for_status()
                return response.json(), manager
        try:
            future = service.probes.start("reconcile", verify, identity=(
                session_id, identifier, transaction_id, initial_digest, resolution))
            evidence, manager = await asyncio.wait_for(asyncio.wrap_future(future), timeout=limit)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            replies.diagnose(service.output, identifier, "verify", exc)
            return web.json_response({"state": "kept_locked", "sessionID": session_id,
                                      "reason": "gateway_recovery_evidence_unavailable"})
        if not isinstance(evidence, dict):
            evidence = {}
        verified_scene = manager.scene if manager else expected_scene
        expected_digest = digest(verified_scene)
        identity_matches = all(
            (name not in evidence and not transaction_id) or
            (type(evidence.get(name)) is int and evidence[name] == getattr(verified_scene, name))
            for name in ("scene_id", "scene_version", "scene_sub_version"))
        if (not service.tasks.binding(session_id)["uncertain"]
                or service.app.sessions.get(session_id) is not session
                or evidence.get("state") != "resolved" or evidence.get("sessionID") != session_id
                or evidence.get("browserID") != browser_id or evidence.get("taskID") != identifier
                or type(evidence.get("taskID")) is not int
                or evidence.get("transactionID") != transaction_id
                or not identity_matches
                or evidence.get("sceneDigest") != expected_digest or digest(expected_scene) != initial_digest
                or not isinstance(evidence.get("resolutionID"), str) or not evidence["resolutionID"].strip()
                or resolution == "new_session" and evidence.get("retired") is not True):
            return web.json_response({"state": "kept_locked", "sessionID": session_id,
                                      "reason": replies.machine_code(evidence.get("reason"), "uncertain_evidence_invalid")})
        if manager:
            recovery.adopt_verified_edit(session, manager, identifier)
            expected_scene = manager.scene
        if pending is not None:
            session.pending_execution_request = None
            session.pending_commands = None
            session.execution_reconciliation = None
        chain = session.conversation_memory.active_failure_chain
        if chain is not None and chain.state.value == "blocked_reconciliation" and chain.last_attempt_turn_id == f"web-{identifier}":
            chain.state = type(chain.state).CANCELLED
            chain.latest_question = None
        session.sync_state = "synchronized"
        session.session_phase = "setup"
        session.platform.lease = None
        session.platform.lease_state = "released"
        session.platform.lease_uncertain = False
        session.recovery_context = None
        service.app._save_session(session_id)
        with service.tasks.lock, service.tasks.db:
            service.tasks.db.execute("UPDATE sessions SET uncertain=0 WHERE id=?", (session_id,))
            if resolution == "new_session":
                service.tasks.db.execute("UPDATE sessions SET active=0,retired=1 WHERE id=?", (session_id,))
        return web.json_response({"state":"resolved","sessionID":None if resolution == "new_session" else session_id,
            "transactionID":transaction_id,"resolution":resolution,
            "scene_id":expected_scene.scene_id,"scene_version":expected_scene.scene_version,
            "scene_sub_version":expected_scene.scene_sub_version,"sceneDigest":digest(expected_scene),
            "resolutionID":evidence["resolutionID"],"reason":"evidence_verified"})

    app.router.add_get("/allocateObjectID", allocate_object_id)
    app.router.add_post("/resolveUncertain", resolve_uncertain)

    async def startup(app):
        # A stalled OLS must never prevent polling or recovery of existing tasks.
        service.schedule_asset_refresh()
        for identifier in service.tasks.queued():
            service.supervisor.offer(identifier)
        service.supervisor.start()

    async def cleanup(app):
        await service.supervisor.close()
        if service.semantic_planner is not None:
            service.semantic_planner.close()
        for session in service.app.sessions.values():
            session.platform.client.close()
        service.probe_client.close()
        service.catalog_client.close()
        service.tasks.close()
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    return app


def serve(args):
    config = BrainConfig.load(args.config)
    with trace_scope("service-startup"):
        service = AgentService(config, gateway_url=args.gateway_url, ols_url=args.ols_url,
                               joint_inventory=args.joint_inventory, camera_id=args.camera_id)
    web.run_app(create_http_app(service), host=args.host, port=args.port)
