"""Loopback-only persistent Agent service. One worker, no Control dispatch."""
from ..session.brain_session import BrainSession
import asyncio
from ..perf_trace import timed, trace_scope, current_trace, attached_trace, interval, stamp, span
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from aiohttp import web
from pydantic import ValidationError
from ..adapters.ols_index import index_by_id
from ..application import BrainApplication
from ..config import BrainConfig
from ..contracts.scene import parse_scene_document
from ..scene.component_access import SceneIndex
from ..scene.component_reference_registry import ComponentReferenceRegistry
from .assets import check_ols
from .gateway import GatewayScenePlatformAdapter, durable_json
from .protocol import PROTOCOL_VERSION, StartTask, SessionRequest, digest, loopback_url, validate_web_scene
from .task_store import TaskStore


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


# Debug evidence is intentionally a bundle, not a caller-selected filesystem
# path.  Keeping the allow-list here makes the HTTP endpoint safe even when a
# provider writes arbitrary text into its raw response.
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
                 joint_inventory=None, camera_id=5, provider=None, platform_factory=None, control_skill_contract=None):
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
        self.tasks = TaskStore(self.output / "agent_tasks.sqlite3")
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
        self.catalog_client = httpx.Client(timeout=httpx.Timeout(1.0, connect=0.5, read=10.0), trust_env=False)

    def platform(self):
        if self.binding is None:
            raise ValueError("session_binding_required")
        if self.platform_override:
            return self.platform_override(self.binding)
        return GatewayScenePlatformAdapter(self.gateway_url, self.binding["browser"],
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
            manifest = self.config.editor_scene_manifests.get(scene.scene_name)
            if manifest is None:
                raise ValueError("web_platform_profile_unsupported")
            scenes = {name: identifier for identifier, name in index_by_id(json.loads(
                (Path(self.config.asset_library_root) / "scenes/scene_index.json").read_text(encoding="utf-8"))).items()}
            identifier = scenes[scene.scene_name]
            template = self.app.codec.load(Path(self.config.asset_library_root) / "scenes" / str(identifier) / (scene.scene_name + ".json"))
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
                                             allow_active_task=request.allowActiveTask,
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
                "camera_id":getattr(session, "camera_id", None),
                "camera_selection_reason":camera_reason if request.camera_id is None else "explicit_configuration",
                "session_phase":getattr(session, "session_phase", "setup"),"active":True, **self.mode_state(session)}

    @timed("web.execute", component="brain.web")
    def execute(self, identifier):
        from ..response_language import responding_in
        record = self.tasks.get(identifier)
        with responding_in(record["response_language"]):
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
        raw_user_command = request.command
        try:
            session = self._bind(request.sessionID)
            scene_before_digest = digest(session.scene) if session.scene is not None else None
            recovered = self._maybe_recover(session, request)
            if isinstance(recovered, dict):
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
                with httpx.Client(timeout=10, trust_env=False) as client:
                    check_started = time.perf_counter()
                    check_ols(client, self.ols_url, self.config.asset_library_root)
                    timing["ols_check_s"] = time.perf_counter() - check_started
            lease_started = time.perf_counter()
            platform.acquire_lease(identifier, scene)
            timing["acquire_lease_s"] = time.perf_counter() - lease_started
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
            try:
                steps = self.decomposition(request, session)
            finally:
                if request.change_kind == "scene_edit":
                    decomposition_pages = getattr(session.pipeline.understanding, "last_decomposition_pages", [])

            if steps is None:
                report, result, trajs = self._run_step(session, platform, request, identifier, request.command)
            else:
                prepared, evidence = self._prepare_scene_robot_composite(request, session, steps)
                result, trajs = self._run_steps(session, platform, request, identifier, steps,
                                               prepared_turns=prepared, understanding_evidence=evidence)
            uncertain = session.sync_state == "unknown"
        except Exception as exc:
            failure_details = {"diagnostic_id": f"task-{identifier}"}
            uncertain = (session is not None and session.sync_state == "unknown") or (platform is not None and platform.lease_uncertain)
            if isinstance(exc, _RecoveryReply):
                result = exc.result
                code = (result.get("error") or {}).get("code")
            else:
                message, code = str(exc), str(exc).split(":", 1)[0]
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
                durable_json(self.output / request.sessionID / "web_failures" / f"{identifier}.json",
                             {"error": str(exc), "taskID": identifier,
                              "http_status": exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None,
                              "response_body": exc.response.text[:8192] if isinstance(exc, httpx.HTTPStatusError) else None})
            if not isinstance(exc, _RecoveryReply):
                result = {"taskID":identifier,"sessionID":request.sessionID,"outcome":"failed", "executed":False,
                    "reply":f"{message}（{code}；诊断 task-{identifier}）",
                    "error":{"code":code,"message":message,"details":failure_details}}
        finally:
            if platform is not None:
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
                    uncertain = True
                    result = {**(result or {}),"outcome":"failed","executed":False,
                              "reply":"会话保存失败，现场状态需要人工确认。",
                              "error":{"code":"checkpoint_write_failed","message":str(exc)}}
        # The state word is the panel's headline, so it has to name what landed.
        # Reading everything that was not "failed" as 任务完成 called a refused
        # capability and an unanswered clarification both successes on an empty stage.
        if result is None:
            result = {"outcome": "failed", "executed": False,
                      "error": {"code": "task_result_missing", "message": "Task produced no result"}}
        timing.pop("_started", None)
        timing["agent_through_release_s"] = time.perf_counter() - started
        result.setdefault("metrics", {})["task_timing"] = timing
        if decomposition_pages:
            result.setdefault("metrics", {})["decomposition_pages"] = decomposition_pages
        result.setdefault("taskID", identifier)
        result.setdefault("sessionID", request.sessionID)
        delivered = {"scene_updated", "answered", "plan_ready", "robot_configured"}
        outcome = result.get("outcome")
        state = ("任务完成" if outcome in delivered
                 else "等待澄清" if outcome == "clarification_required" else "任务失败")
        from ..response_language import localize_public
        localize_public(result, request.language)
        conversation = self._record_conversation_turn(
            request, identifier, result, scene_before_digest, uncertain,
            raw_user_command=raw_user_command)
        if conversation is not None:
            result["conversation"] = conversation
        self.tasks.update(identifier, state, result, uncertain=uncertain, terminal=True)
        # Playback rides after the lease: releasing is what stops a browser that is
        # already playing, so the clips have to go out once the lock is gone.
        return trajs

    @timed("recovery.resolve", component="brain.web")
    def _maybe_recover(self, session, request):
        """Ask the independent R round only for a chained continuation."""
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
        if not getattr(self.config, "conversation_recovery_enabled", True):
            return request.command
        memory = getattr(session, "conversation_memory", None)
        chain = memory.active_failure_chain if memory is not None else None
        # Unknown effects cannot be escaped by a new-task flag or a preview.
        if chain is not None and chain.state.value == "blocked_reconciliation":
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "当前失败链仍待现场核验，请先处理恢复状态。",
                    "error": {"code": "conversation_recovery_blocked", "message": chain.state.value}}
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
        if chain is not None and getattr(request, "new_task", False):
            chain.state = type(chain.state).SUPERSEDED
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
        # A failed turn must not make the next complete instruction inherit the
        # failed turn's entities.  Do a side-effect-free normal understanding
        # pass before invoking the recovery model.  This deliberately happens
        # after the explicit ``new_task`` escape hatch, and before any lease,
        # editor or planner work.  Short continuations such as "左边的" are not
        # accepted by this gate and therefore continue through failure_context.
        # A previous recovery attempt can itself have become blocked_system
        # (for example when the recovery model returned an invalid decision).
        # That must not permanently trap the conversation: a complete new
        # instruction is still safe to preview and can supersede the stale
        # chain without touching the scene, lease, or control backend.  The
        # preview remains strictly side-effect free; only an accepted,
        # executable payload passes this gate.  Exhausted chains use the same
        # rule so an explicit new task can recover without a manual reset.
        from ..semantics.recovery_routing import continuation_candidate, independent_task_candidate
        catalog = getattr(getattr(self.app, "pipeline", None), "asset_catalog", None)
        recovery_names = [name for item in getattr(catalog, "models", ())
                          for name in (item.name, getattr(item, "display_name", None),
                                       getattr(item, "display_name_chinese", None), *item.aliases) if name]
        for obj in getattr(getattr(session, "scene", None), "objects", ()):
            recovery_names.append(obj.object_name_in_scene)
            for component in obj.components:
                if component.component_type == "Semantic":
                    recovery_names.append(component.properties.get("semantic_name"))
        # Route a complete current instruction before invoking R.  A complete
        # task must supersede stale selection/destination amendments even when
        # its side-effect-free preview later returns clarification or a missing
        # asset; otherwise the old chain can reject it as u_condition_lost.
        if chain is not None and independent_task_candidate(request.command, asset_names=recovery_names):
            chain.state = type(chain.state).SUPERSEDED
            chain.latest_question = None
            session.last_recovery_evidence = None
            return request.command
        if chain is not None and not continuation_candidate(request.command, asset_names=recovery_names) and chain.state.value in {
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
        from ..models.failure_context import FailureContextHistoryItem, FailureContextRequest
        history = [FailureContextHistoryItem(turn_id=t.turn_id, user=t.raw_user_text,
                    assistant=t.assistant_final_text, outcome=t.final_outcome,
                    error_code=t.final_error_code, effective_instruction=t.effective_instruction,
                    effects=t.effect_evidence.model_dump(mode="json")) for t in memory.recent_turns]
        payload = FailureContextRequest(current_user_text=request.command,
            root_failure_turn_id=chain.root_failure_turn_id, history=history,
            latest_task_draft=chain.semantic_draft.model_dump(mode="json") if chain.semantic_draft else {},
            # Raw provider responses/timing belong to the audit journal, not
            # the recovery prompt. Keep the validated phase semantics/effects.
            step_ledger=[item.model_dump(mode="json", exclude={"understanding_evidence"})
                         for item in chain.step_ledger],
            unresolved_slots=(chain.semantic_draft.unresolved_slots if chain.semantic_draft else []),
            current_scene_context={"scene_digest": digest(session.scene) if session.scene else None},
            policy_summary=chain.policy_snapshot,
            allowed_recovery_actions=["continue_task", "revise_task", "new_task", "ask_user", "cancel_chain"])
        # Never truncate a negation, unit, target or step ledger to fit a
        # prompt budget.  Ask the user to simplify instead and leave the
        # existing chain untouched; this is still one recovery attempt, not a
        # provider call or an automatic retry loop.
        serialized_payload = json.dumps(payload.model_dump(mode="json"), ensure_ascii=False,
                                         separators=(",", ":"))
        if len(serialized_payload) > self.config.conversation_recovery_max_input_chars:
            chain.state = type(chain.state).WAITING_USER
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "clarification_required", "executed": False,
                    "clarification_question": "补充信息过长，请保留对象、数量、方向和距离等关键条件后重新说明。",
                    "reply": "恢复上下文超过安全预算，未截断关键条件；请简化补充说明后重试。",
                    "error": {"code": "context_budget_exceeded", "message": "failure context input budget exceeded"}}
        chain_revision = chain.lifecycle_revision
        try:
            chain.state = type(chain.state).RESOLVING
            call_offset = len(getattr(provider, "calls", []))
            try:
                decision = provider.recover_failure(payload)
            finally:
                # R runs before U resets the provider's diagnostics. Persist
                # its real input/output now, including rejected responses.
                if getattr(self, "output", None) is not None:
                    key = hashlib.sha256(request.clientRequestID.encode("utf-8")).hexdigest()
                    durable_json(self.output / request.sessionID / "conversation" / "recovery" / f"{key}.json", {
                        "client_request_id": request.clientRequestID,
                        "request": payload.model_dump(mode="json"),
                        "raw_response": getattr(provider, "last_raw_text", {}).get("failure_context"),
                        "parsed_response": getattr(provider, "last_raw_values", {}).get("failure_context"),
                        "model_calls": [c for c in getattr(provider, "calls", [])[call_offset:]
                                        if c.get("stage") == "failure_context"],
                    })
            if chain.lifecycle_revision != chain_revision:
                raise ValueError("failure_context_chain_revision_conflict")
            from ..semantics.recovery_guard import validate_recovery_decision, validate_recovery_scope
            validate_recovery_decision(decision, root_failure_turn_id=chain.root_failure_turn_id,
                                       known_turn_ids={t.turn_id for t in memory.recent_turns},
                                       completed_step_ids={x.step_id for x in chain.step_ledger if x.completed_outcome},
                                       allowed_actions=set(payload.allowed_recovery_actions))
            validate_recovery_scope(decision, root_instruction=chain.root_instruction,
                                    latest_task_draft=chain.semantic_draft.model_dump(mode="json")
                                    if chain.semantic_draft else None,
                                    current_user_text=request.command)
        except Exception as exc:
            chain.state = type(chain.state).BLOCKED_SYSTEM
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "failed", "executed": False,
                    "reply": "无法安全核验这次补充说明，原失败链保持不变。",
                    "error": {"code": "failure_context_invalid", "message": str(exc)}}
        if decision.decision == "ask_user":
            chain.latest_question = decision.question
            chain.state = type(chain.state).WAITING_USER
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "clarification_required", "executed": False,
                    "clarification_question": decision.question,
                    "reply": decision.question,
                    "error": {"code": "failure_context_ask_user", "message": decision.question}}
        if decision.decision == "cancel_chain":
            chain.state = type(chain.state).CANCELLED
            return {"taskID": "pending", "sessionID": request.sessionID,
                    "outcome": "clarification_required", "executed": False,
                    "reply": "已取消当前失败链。", "error": {"code": "failure_chain_cancelled", "message": "cancelled"}}
        if decision.decision == "new_task":
            chain.state = type(chain.state).SUPERSEDED
            return request.command
        chain.state = type(chain.state).WAITING_USER
        # Keep the fields that R accepted in the durable semantic draft as
        # evidence, but do not mark the draft executable.  The normal U round
        # still has to validate the complete instruction before any editor,
        # planner or execution side effect is allowed.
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
        try:
            session = self.app.get_session(request.sessionID)
            memory = session.conversation_memory
            turn_id = f"web-{task_id}"
            error = result.get("error") or {}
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
                                                        StepLedgerEntry, SelectionDecision)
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
                step_ledger=[item.model_copy(deep=True) for item in session.pending_step_ledger],
            )
            # Planning-only delivery is successful interpretation, not a
            # failed execution. It must not create an R chain or authorize
            # later replay. Unknown external effects still require recovery.
            failed = outcome in {"failed", "clarification_required"} or effect_unknown
            if (result.get('execution') or {}).get('simulation_discarded') and not effect_unknown:
                # Failed simulation is diagnostic history, not a resumable
                # partially executed physical task. Next input starts normally.
                memory.upsert_turn(turn)
                if memory.active_failure_chain is not None:
                    memory.active_failure_chain.state = FailureChainState.CANCELLED
                    memory.active_failure_chain.latest_question = None
            elif failed and memory.active_failure_chain is not None and memory.active_failure_chain.state in {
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
                chain = memory.begin_failure(turn, question=result.get("clarification_question"),
                                     draft=draft,
                                             policy={"prefer_auto_resolve": bool(getattr(session, "prefer_auto_resolve", False)),
                                             "max_failed_user_turns": self.config.conversation_recovery_max_failed_user_turns})
                if uncertain or (result.get("recovery_context") or {}).get("lease_state") in {"unknown", "quarantine"}:
                    chain.state = FailureChainState.BLOCKED_RECONCILIATION
                step_records = (result.get("metrics") or {}).get("steps", []) if isinstance(result.get("metrics"), dict) else []
                if not step_records:
                    step_records = [{"step": 1, "instruction": request.command,
                                     "outcome": outcome, "state": "stopped", "execution": result.get("execution")}]
                chain.step_ledger = [StepLedgerEntry(
                    step_id=f"step-{item.get('step', index + 1)}",
                    original_step_index=int(item.get("step", index + 1)),
                    instruction=str(item.get("instruction") or request.command),
                    status=("committed" if item.get("state") == "completed" and item.get("outcome") == "scene_updated"
                            else "answered" if item.get("state") == "completed" and item.get("outcome") == "answered"
                            else "executed_confirmed" if item.get("executed")
                            else "clarification" if item.get("outcome") == "clarification_required"
                            else "rejected" if item.get("outcome") == "failed" else "not_run"),
                    request_ids=[str(item["request_id"])] if item.get("request_id") else [],
                    confirmed_effects=[str(command["command_id"]) for command in
                        (item.get("execution") or {}).get("steps", []) if command.get("status") == "success"]
                        if (item.get("execution") or {}).get("effect") == "partial" else [],
                    receipts=list(result.get("commitReceipts") or []))
                    for index, item in enumerate(step_records)]
                if turn.step_ledger:
                    # Preserve the pre-dispatch semantic checkpoint, actual
                    # per-step receipts and no-replay evidence, not a lossy
                    # reconstruction from the user-facing summary.
                    chain.step_ledger = [item.model_copy(deep=True) for item in turn.step_ledger]
                chain.selection_decisions = list(turn.auto_selection_decisions)
            elif memory.active_failure_chain is not None and memory.active_failure_chain.state not in {
                    FailureChainState.EXHAUSTED, FailureChainState.BLOCKED_RECONCILIATION,
                    FailureChainState.SUPERSEDED}:
                memory.active_failure_chain.state = FailureChainState.RESOLVED
                memory.upsert_turn(turn)
            else:
                memory.upsert_turn(turn)
            self.app._save_session(request.sessionID)
            chain = memory.active_failure_chain
            conversation = {
                "turn_id": turn.turn_id,
                "root_failure_turn_id": chain.root_failure_turn_id if chain else None,
                "chain_state": chain.state.value if chain else None,
                "failed_user_turns": chain.failed_user_turn_count if chain else 0,
                "max_failed_user_turns": self.config.conversation_recovery_max_failed_user_turns,
                "continuation_available": bool(chain and chain.state.value == "waiting_user"),
                "prefer_auto_resolve": bool(getattr(session, "prefer_auto_resolve", False)),
            }
            from ..session.conversation_journal import ConversationJournal
            ConversationJournal(self.app.store.directory(request.sessionID)).write(
                turn.turn_id, {"turn": turn.model_dump(mode="json"), "conversation": conversation})
            # The durable failure chain now owns the completed ledger.  Clear
            # the pre-dispatch checkpoint only after that hand-off is written;
            # if the process dies earlier, recovery can inspect the pending
            # step statuses instead of assuming no effect occurred.
            if getattr(session, "pending_step_ledger", None):
                session.pending_step_ledger = []
                self.app._save_session(request.sessionID)
            session.last_recovery_evidence = None
            return conversation
        except Exception as exc:
            # Auditing must never turn a completed task into a second failure;
            # preserve the task result and leave the diagnostic in the server log.
            self.progress[task_id] = f"conversation_memory_write_failed:{exc}"
            return None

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
        from ..models.task_decomposition import DecompositionClarification
        from ..scene.initial_robot import split_initial_robot
        initial_robot, command = split_initial_robot(request.command)
        try:
            value = session.pipeline.decompose(command or request.command, scene=session.scene,
                                               **({"dialogue": session.dialogue, "mode_context":session.mode_context()} if isinstance(session, BrainSession) else {}),
                                               original_instruction=request.command if initial_robot else None)
        except DecompositionClarification as exc:
            raise _RecoveryReply({"outcome": "clarification_required", "executed": False,
                                  "reply": str(exc), "clarification_question": str(exc),
                                  "error": {"code": "decomposition_ambiguous", "message": str(exc)}}) from exc
        if value is None:
            return None
        steps = list(value.steps)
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
                  prepared_turn=None):
        """One turn plus every side effect that turn is allowed to have.

        A scene edit commits inside ``app.handle``; an exported plan is dispatched
        here, after the live reading proves the browser still shows the world the
        plan was derived from.  Playback is deliberately not part of the step --
        the clips leave only once the lease does, so the caller keeps them.
        """
        from .camera_policy import choose_camera
        prepared_kwargs = {"prepared_turn": prepared_turn} if prepared_turn is not None else {}
        turn_started = time.perf_counter()
        report = self.app.handle(instruction, session_id=request.sessionID, origin="internal_step",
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
        if result["outcome"] == "plan_ready" and "commands" in report.artifacts:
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
                          execution_capability=session.execution_capability)
        result["sceneDigest"] = digest(session.scene) if session.scene else None
        result["commitReceipts"] = list(platform.receipts)
        return report, result, trajs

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
        if prepared_turns is None:
            steps, segment_sources = execution_segments(steps)
        else:
            if len(steps) != len(prepared_turns) or any(
                    s.instruction != t.instruction or s.kind != t.turn_kind
                    for s, t in zip(steps, prepared_turns)):
                raise ValueError("composite_prepared_steps_mismatch")
            segment_sources = [[step.instruction] for step in steps]
        all_steps = list(steps)
        results, records, trajs = [], [], []
        prior_ledger = []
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
            ledger.request_ids.append(report.request_id)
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
            ledger = session.pending_step_ledger[index - 1]
            ledger.status = "processing"
            if session.scene is not None:
                ledger.scene_before = {"scene_id": session.scene.scene_id,
                    "scene_version": session.scene.scene_version,
                    "scene_sub_version": session.scene.scene_sub_version,
                    "scene_digest": digest(session.scene)}
            ledger.task_revision += 1
            self.app._save_session(request.sessionID)
            self.progress[identifier] = f"拆分执行 {index}/{len(all_steps)} · {step.instruction}"
            receipts_before = len(platform.receipts)
            expected_kind = step.kind.value
            prepared_kwargs = ({"prepared_turn": prepared_turns[index - 1]}
                               if prepared_turns is not None else {})
            with span("web.step_attempt", source="web/service.py:AgentService._run_steps", step_index=index, attempt=1):
                report, result, step_trajs = self._run_step(session, platform, request, identifier, step.instruction,
                                                           expected_turn_kind=expected_kind, **prepared_kwargs)
            attempts = 1
            while (attempts < self.MAX_STEP_ATTEMPTS and len(platform.receipts) == receipts_before
                   and (result.get("error") or {}).get("code") in self.RETRYABLE_EXECUTION_CODES
                   and self._retry_allowed(result)):
                attempts += 1
                self.progress[identifier] = f"拆分执行 {index}/{len(all_steps)} · 第 {attempts} 次尝试 · {step.instruction}"
                with span("web.retry", source="web/service.py:AgentService._run_steps", step_index=index, attempt=attempts):
                    report, result, step_trajs = self._run_step(session, platform, request, identifier, step.instruction,
                                                               expected_turn_kind=expected_kind, **prepared_kwargs)
            trajs += step_trajs
            results.append(result)
            record = {"step": index, "segment_id": f"segment-{index}",
                      "source_instructions": segment_sources[index - 1],
                      "execution": result.get("execution"),
                      "robot_mode": result.get("robot_mode"),
                      "kind": getattr(getattr(report, "turn_kind", None), "value", getattr(report, "turn_kind", None)) or step.kind.value,
                      "decomposition_kind": step.kind.value, "instruction": step.instruction,
                      "request_id": report.request_id, "outcome": result["outcome"],
                      "attempts": attempts,
                      "executed": bool(result.get("executed")), "verdict": self.verdict(result),
                      # A rejected receipt is the gateway saying "nothing landed", so it must not
                      # be counted as a commit: the step that drew it changed no world.
                      "commits": sum(1 for item in platform.receipts[receipts_before:]
                                     if item.get("status") == "committed"),
                      "artifacts": sorted(result.get("_artifact_paths") or {})}
            if attempts > 1:
                record["verdict"] += f"、第 {attempts} 次尝试"
            if record["outcome"] in {"clarification_required", "failed"}:
                record["state"] = "stopped"
                checkpoint_step(ledger, record, report, result, attempts, platform.receipts[receipts_before:])
                records.append(record)
                break
            if record["outcome"] == "plan_ready" and index < len(all_steps):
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
            if index < len(all_steps) and result.get("executed") and execution.get("holding_object"):
                # A run that ends with the gripper occupied has no follow-up: the rebuild
                # starts with empty fingers, so the held object would be in two places at
                # once.  Single-step turns keep today's behavior; only the chain stops.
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
                f"{self._step_mark(record['step'])}{record['instruction']}（{record['verdict']}）"
                for record in done) + "。")
        if stopped is not None:
            index = stopped["step"]
            if stopped.get("stop_reason") == "plan_not_executed":
                parts.append(f"第 {index} 步「{stopped['instruction']}」只生成了计划、尚未执行，"
                             f"后续步骤需要机器人空闲后再说。")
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
        for item in results:
            for key in ("plan", "planSummary", "clarification_question"):
                if item.get(key) is not None:
                    result.setdefault(key, item[key])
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
        outcome = {"scene_updated":"scene_updated","answered":"answered","commands_exported":"plan_ready",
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
            if result.get("reply"):
                result["reply"] += f"（{result['error']['code']}；诊断 {report.request_id}）"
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
        if isinstance(result.get("error"), dict) and result["error"].get("code") in {
                "web_platform_profile_unsupported", "capability_unsupported", "robot_profile_not_registered",
                "robot_setup_profile_not_registered", "dual_planner_capability_unsupported",
                "dual_recipe_capability_unsupported", "control_dual_arm_not_ready"}:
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
        legs = [self._probe_model, self._probe_assets, self._probe_control]
        if active:
            legs.append(lambda: self._probe_browser(active["browser"]))
        with ThreadPoolExecutor(max_workers=len(legs)) as pool:
            for future in [pool.submit(leg) for leg in legs]:
                status.update(future.result())
        # Keep the public capability shape stable: probe results are flattened
        # internally, then control readiness is placed under capabilities rather
        # than accidentally becoming a second top-level ``control`` field.
        if "control_status" in status:
            status["capabilities"]["control"] = status.pop("control_status")
        for record in self._active_records():
            if not record["terminal"]:
                status["tasks"]["active_task_id"] = record["id"]
                break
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
            return {"assets": {"matched": False, "error": str(exc)}, "asset_detail": {"matched": False, "error": str(exc)}}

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

    def _active_records(self):
        with self.tasks.lock:
            rows = self.tasks.db.execute("SELECT id FROM tasks WHERE terminal=0").fetchall()
        return [self.tasks.get(row["id"]) for row in rows]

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
        while True:
            identifier = await self.queue.get()
            diagnostic = self.perf_pending.pop(identifier, None)
            trace = diagnostic[0] if diagnostic else None
            if diagnostic:
                interval(trace, "web.queue.wait", diagnostic[1],
                         source="web/service.py:AgentService.work", task_id=identifier, wait_kind="queue")
            try:
                with attached_trace(trace):
                    trajs = await asyncio.to_thread(self.execute, identifier)
                    await asyncio.to_thread(self.play, identifier, trajs)
            except Exception as exc:
                self.tasks.update(identifier, "任务失败", {"outcome":"failed","executed":False,
                    "error":{"code":"worker_failed","message":str(exc)}}, uncertain=True)
            finally:
                if trace is not None:
                    trace.flush()
                self.task_timing.pop(identifier, None)
                self.progress.pop(identifier, None)
                self.queue.task_done()


def create_http_app(service):
    @web.middleware
    async def errors(request, handler):
        try:
            if urlsplit('http://' + request.host).hostname not in {'127.0.0.1', 'localhost', '::1'}:
                raise ValueError('loopback_host_required')
            if request.method == "POST":
                if request.content_type != "application/json":
                    raise ValueError("application_json_required")
                if request.headers.get("Origin") not in {None, service.gateway_url}:
                    raise ValueError("origin_not_allowed")
            return await handler(request)
        except (ValueError, ValidationError, LookupError) as exc:
            text = str(exc)
            code = text.split(":", 1)[0]
            status = 404 if code in {"task_not_found","session_not_found","artifact_not_found"} else 422 if code in {
                "web_platform_profile_unsupported", "capability_unsupported", "robot_profile_not_registered",
                "robot_setup_profile_not_registered", "dual_planner_capability_unsupported",
                "dual_recipe_capability_unsupported", "control_dual_arm_not_ready", "robot_joint_inventory_missing"} else 409 if code in {
                "task_busy","idempotency_conflict","session_browser_not_active","session_reconciliation_required"} else 400
            payload = {"error": {"code": code, "message": text}}
            if code in {"web_platform_profile_unsupported", "capability_unsupported", "robot_profile_not_registered",
                        "robot_setup_profile_not_registered", "dual_planner_capability_unsupported",
                        "dual_recipe_capability_unsupported", "control_dual_arm_not_ready"}:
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

    def task_id(request):
        value = request.query.get("taskID", request.match_info.get("taskID", ""))
        if not value.isascii() or not value.isdigit() or not 0 < int(value) <= 2**53-1:
            raise ValueError("invalid_task_id")
        return int(value)

    @timed("web.accept", component="brain.web")
    async def start(request):
        payload = await request.json()
        if not isinstance(payload, dict) or not {"sessionID", "clientRequestID", "browserID", "sceneDigest"} <= payload.keys():
            raise ValueError("session_context_required: create/restore an explicit session first")
        value = StartTask.model_validate(payload)
        if value.change_kind == "platform_rebind":
            service.config.release_policy.deny_dynamic_platform()
        parsed = validate_web_scene(value.scene)
        if not value.command.strip() or digest(value.scene) != value.sceneDigest:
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
            if not binding["active"] or binding["browser"] != value.browserID:
                raise ValueError("session_browser_not_active")
            if binding["uncertain"]:
                raise ValueError("session_reconciliation_required")
            # A committed request legitimately contains the pre-commit Scene
            # (including a first-turn empty Scene). Return its existing receipt
            # before checking that snapshot against the now-current Scene.
            # Binding and exact payload fingerprint still gate this read.
            existing = service.tasks.matching_request(value)
            if existing is not None:
                return web.json_response({"taskID": existing["id"], "state": existing["state"],
                                          "terminal": existing["terminal"], "code": 0})
            session = service._bind(value.sessionID)
            service.validate_scene(value.scene, session)
            record, fresh = service.tasks.submit(value)
            if fresh:
                service.tasks.update(record["id"], "已进入队列", terminal=False)
                trace = current_trace()
                if trace is not None:
                    trace.deferred = True
                    service.perf_pending[record["id"]] = (trace, stamp())
                service.task_timing[record["id"]] = {"enqueued": time.perf_counter()}
                await service.queue.put(record["id"])
            current = service.tasks.get(record["id"])
            return web.json_response({"taskID":record["id"],"state":current["state"],
                                      "terminal":current["terminal"],"code":0})

    async def state(request):
        record = service.tasks.get(task_id(request))
        from ..response_language import state_text
        return web.json_response({"taskID":record["id"], **state_text(record["state"], record["response_language"]), "state":record["state"],"terminal":record["terminal"],
                                  "state_detail":service.progress.get(record["id"])})

    async def failure(request):
        record = service.tasks.get(task_id(request))
        result = record["result"] or {}
        return web.json_response({"taskID":record["id"],"terminal":record["terminal"],
            "failureReason":((result.get("error") or {}).get("message") or result.get("reply"))
                if record["terminal"] and result.get("outcome") == "failed" else None})

    async def result(request):
        record = service.tasks.get(task_id(request))
        value = record["result"]
        if value:
            value = dict(value)
            if "response_language" not in value:
                from ..response_language import localize_public
                localize_public(value, record["response_language"])
            # Auditable upgrade for the old worker: its HTTPStatusError at acquireSceneLease
            # occurs before all writes. A lost grant is still possible; Gateway must fence and
            # inspect its own lease before recovery. Never infer a commit outcome this way.
            error = value.get("error") or {}
            if ("recovery_context" not in value and record["terminal"] and value.get("outcome") == "failed"
                    and error.get("code", "").startswith(("Server error '503", "Client error '409"))
                    and f"for url '{service.gateway_url}/acquireSceneLease'" in error.get("message", "")):
                value["recovery_context"] = {"lease_state": "unknown", "write_attempted": False,
                                             "transactionID": None, "source": "legacy_acquire_failure"}
            names = value.get("_artifact_paths", value.get("artifacts", {}))
            if isinstance(names, dict):
                value["artifacts"] = [{"name": name, "url": f"/tasks/{record['id']}/artifacts/{quote(name)}"}
                                      for name in names if name in {"scene_config", "scene_patch", "commands", "sequence_handoff", "query_result", "debug"}]
        return web.json_response({**{k:v for k,v in value.items() if not k.startswith("_")},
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
                if item["id"] in service.app.sessions:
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
                    checkpoint = service.app.store.load(item["id"])
                    if checkpoint is not None:
                        item.update(service.mode_state(checkpoint))
                        item["session_phase"] = checkpoint.session_phase
                        item["camera_id"] = checkpoint.camera_id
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
        if name not in {"scene_config","scene_patch","commands","sequence_handoff","query_result","debug"}:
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
        return web.FileResponse(path, headers={"Content-Disposition":f'attachment; filename="{name}.json"'})

    async def health(request):
        return web.json_response(await asyncio.to_thread(service.health))

    async def brain_capabilities(request):
        return web.json_response({
            "protocol": PROTOCOL_VERSION,
            **service.planning_capabilities(),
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

    async def resolve_uncertain(request):
        payload = await request.json()
        async with service.mutex:
            return await reconcile_session(payload)

    async def reconcile_session(payload):
        browser_id = payload.get("browserID")
        session_id = payload.get("sessionID")
        if not browser_id or not session_id:
            raise ValueError("session_context_required")
        transaction_id = payload.get("transactionID")
        resolution = payload.get("resolution", "resume")
        if transaction_id is not None and (not isinstance(transaction_id, str) or not transaction_id.strip()):
            raise ValueError("transaction_id_invalid")
        if resolution not in {"resume", "new_session"}:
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
        if session.recovery_context is not None:
            raise ValueError("control_reconciliation_required")
        if pending is not None or session.execution_reconciliation is not None:
            from ..adapters.subprocess_execution import SubprocessExecutionAdapter
            runner = service.execution()
            ledger = session.execution_reconciliation or {}
            recovery = result.get("recovery_context") or {}
            if not (pending and session.scene is not None and not session.pending_step_ledger
                    and ledger.get("control_started") is True
                    and pending == ledger.get("request_id") == (result.get("execution") or {}).get("request_id")
                    and ledger.get("input_scene_digest") == digest(session.scene)
                    and (session.pending_commands or {}).get("request_id") == pending
                    and result.get("outcome") == "failed" and recovery.get("write_attempted") is False
                    and not (transaction_id or recovery.get("transactionID"))
                    and isinstance(runner, SubprocessExecutionAdapter)
                    and runner.has_failed_simulation_snapshot(pending, ledger["input_scene_digest"])):
                raise ValueError("control_reconciliation_required")
        if transaction_id is None:
            transaction_id = (result.get("recovery_context") or {}).get("transactionID")
        expected_scene = session.scene or service.validate_scene(record["payload"]["scene"], session)
        # The gateway itself fences the old task and reads the live target session. Neither
        # a caller-supplied receipt nor a boolean assertion can authorize this transition.
        def verify():
            with httpx.Client(timeout=25, trust_env=False) as client:
                response = client.post(service.gateway_url + "/resolveUncertain", json={
                    "sessionID": session_id, "browserID": browser_id, "taskID": identifier,
                    "transactionID": transaction_id, "expected_digest": digest(expected_scene), "resolution": resolution})
                response.raise_for_status()
                return response.json()
        try:
            evidence = await asyncio.to_thread(verify)
        except (httpx.HTTPError, ValueError):
            return web.json_response({"state": "kept_locked", "sessionID": session_id,
                                      "reason": "gateway_recovery_evidence_unavailable"})
        if (evidence.get("state") != "resolved" or evidence.get("sessionID") != session_id
                or evidence.get("browserID") != browser_id or evidence.get("taskID") != identifier
                or evidence.get("sceneDigest") != digest(expected_scene) or not evidence.get("resolutionID")
                or resolution == "new_session" and evidence.get("retired") is not True):
            return web.json_response({"state": "kept_locked", "sessionID": session_id,
                                      "reason": evidence.get("reason", "uncertain_evidence_invalid")})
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
                service.tasks.db.execute("UPDATE sessions SET active=0 WHERE id=?", (session_id,))
        return web.json_response({"state":"resolved","sessionID":None if resolution == "new_session" else session_id,
            "transactionID":transaction_id,"resolution":resolution,
            "scene_id":expected_scene.scene_id,"scene_version":expected_scene.scene_version,
            "scene_sub_version":expected_scene.scene_sub_version,"sceneDigest":digest(expected_scene),
            "resolutionID":evidence["resolutionID"],"reason":"evidence_verified"})

    app.router.add_get("/allocateObjectID", allocate_object_id)
    app.router.add_post("/resolveUncertain", resolve_uncertain)

    async def startup(app):
        # Finish the first catalog walk before aiohttp accepts requests.  The Gateway's /health
        # relay has a three-second deadline, while check_ols may read dozens of OLS assets.  Later
        # TTL refreshes stay in the background, so a health probe never waits on the catalog.
        if service.config.asset_library_root:
            verdict = await asyncio.to_thread(service._asset_verdict)
            service.assets_check = (time.monotonic(), verdict)
        service.worker = asyncio.create_task(service.work())

    async def cleanup(app):
        # Do not cancel a thread while it may still commit a scene.
        await service.queue.join()
        service.worker.cancel()
        try:
            await service.worker
        except asyncio.CancelledError:
            pass
        for session in service.app.sessions.values():
            session.platform.client.close()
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
