"""Full-stack batch runner for AgentService + WebEditor Gateway.

This module deliberately stops at Brain's plan boundary.  It never talks to
Control and treats a missing or stale browser screenshot as evidence failure,
not as a successful test.
"""
from __future__ import annotations

import base64
import json
import re
import shutil
import struct
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin

import httpx

from .batch import load_batch_input
from .batch_oracle import confirmed_simulation, evaluate_turn
from .contracts.scene import parse_scene_document
from .web.protocol import digest


class BatchHttpError(RuntimeError):
    def __init__(self, status, body):
        super().__init__(f"http_{status}: {body}")
        self.status = status
        self.error = body.get("error", {}) if isinstance(body, dict) else {}


_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_ARTIFACTS = {"scene_config", "scene_patch", "commands", "query_result", "debug"}

_RESULT_COLUMNS = [
    "用户指令", "真实浏览器场景截图", "系统返回的任务结果",
    "session", "difficulty", "category", "round", "taskID",
    "scene_id", "scene_version", "scene_sub_version", "sceneDigest",
    "camera_id", "outcome", "terminal", "executed", "error_code",
    "diagnostic_id", "artifacts", "evidence_directory",
    "asset_role_mapping", "parent_flow_id", "random_seed",
    "test_id", "parent_test_id", "coverage_tag", "expected_outcome", "expected_error_codes",
    "expected_scene_change", "assertion_profile", "assertion_result",
    "expected_assertions", "classification",
    "semantic_classification", "evidence_status",
    "oracle_status", "oracle_checks", "oracle_errors", "actual_outcome",
    "catalog_revision", "runtime_catalog_revision", "variant_id", "equivalence_group", "fixture_id", "asset_seed",
    "parent_run_id", "parent_scene_digest", "catalog_scenario",
]


def _write_results_workbook(root: Path, rows: list[dict]) -> Path | None:
    """Write the reader-facing batch result workbook when the optional extra is installed.

    The service must keep producing JSON evidence even on minimal installations,
    so a missing ``openpyxl`` dependency is recorded instead of turning a
    completed batch into a transport failure.  ``pip install -e '.[batch]'``
    enables the workbook export.
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
    except ImportError as exc:
        (root / "batch_test_results.error.json").write_text(
            json.dumps({"code": "batch_results_requires_openpyxl",
                        "message": "Install the optional batch extra: pip install -e '.[batch]'",
                        "detail": str(exc)}, ensure_ascii=False, indent=2), encoding="utf-8")
        return None

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "results"
    sheet.append(_RESULT_COLUMNS)
    header_fill = PatternFill("solid", fgColor="1F4E78")
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in rows:
        scene = row.get("scene") if isinstance(row.get("scene"), dict) else {}
        screenshot = row.get("screenshot") if isinstance(row.get("screenshot"), dict) else {}
        evidence = row.get("evidence_directory")
        if not evidence:
            session = row.get("output_name") or _safe(str(row.get("session", "session")), "session")
            turn = int(row.get("turn", 0) or 0)
            evidence = str(root / "sessions" / session / "turns" / f"{turn:04d}")
        screenshot_path = Path(evidence) / "screenshot.png"
        screenshot_value = ""
        if screenshot.get("status") == "captured" and screenshot_path.is_file():
            screenshot_value = str(screenshot_path)
        artifacts = row.get("artifacts", {})
        system_result = row.get("result") or row.get("error") or {
            "outcome": row.get("outcome"), "status": row.get("status"),
            "executed": row.get("executed", False),
        }
        values = [
            row.get("instruction", ""), screenshot_value,
            json.dumps(system_result, ensure_ascii=False, separators=(",", ":")),
            row.get("session", ""), row.get("difficulty", ""), row.get("category", ""),
            row.get("turn", ""), row.get("taskID", ""), scene.get("scene_id", ""),
            scene.get("scene_version", ""), scene.get("scene_sub_version", 0),
            scene.get("sceneDigest", ""), screenshot.get("camera_id", row.get("camera_id", "")),
            row.get("outcome", ""), row.get("terminal", ""), row.get("executed", False),
            row.get("error_code", ""), row.get("diagnostic_id", ""),
            json.dumps(artifacts, ensure_ascii=False), evidence,
            json.dumps(row.get("asset_role_mapping", {}), ensure_ascii=False),
            row.get("parent_flow_id", ""), row.get("random_seed", ""),
            row.get("test_id", ""), row.get("parent_test_id", ""), row.get("coverage_tag", ""),
            row.get("expected_outcome", ""), "|".join(row.get("expected_error_codes", []) or []),
            row.get("expected_scene_change", ""), row.get("assertion_profile", ""), row.get("assertion_result", "not_checked"),
            json.dumps(row.get("expected_assertions", {}), ensure_ascii=False), row.get("classification", ""),
            row.get("semantic_classification", row.get("classification", "")), row.get("evidence_status", ""),
            row.get("oracle_status", "not_checked"), json.dumps(row.get("oracle_checks", []), ensure_ascii=False),
            json.dumps(row.get("oracle_errors", []), ensure_ascii=False), row.get("actual_outcome", row.get("outcome", "")),
            row.get("catalog_revision", ""), row.get("runtime_catalog_revision", ""), row.get("variant_id", ""), row.get("equivalence_group", ""),
            row.get("fixture_id", ""), row.get("asset_seed", ""), row.get("parent_run_id", ""),
            row.get("parent_scene_digest", ""), row.get("catalog_scenario", ""),
        ]
        sheet.append(values)
        current = sheet.max_row
        if screenshot_value:
            cell = sheet.cell(current, 2)
            cell.hyperlink = Path(screenshot_value).as_uri() if Path(screenshot_value).is_absolute() else screenshot_value
            cell.style = "Hyperlink"
        sheet.cell(current, 3).alignment = Alignment(wrap_text=True, vertical="top")
    widths = {1: 34, 2: 42, 3: 60, 4: 24, 5: 10, 6: 24, 7: 8,
              8: 16, 9: 12, 10: 14, 11: 16, 12: 70, 13: 12, 14: 24,
              15: 10, 16: 10, 17: 30, 18: 24, 19: 36, 20: 50,
              21: 36, 22: 24, 23: 14, 24: 22, 25: 45, 26: 40, 27: 22,
              28: 24, 29: 16, 30: 22, 31: 28, 32: 40, 33: 30, 34: 28}
    for index, width in widths.items():
        sheet.column_dimensions[chr(64 + index) if index <= 26 else "A"].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    output = root / "batch_test_results.xlsx"
    workbook.save(output)
    return output


def _safe(value: str, fallback: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-")
    return value[:80] or fallback


def _classify_batch_error(error: Exception) -> tuple[str, str, dict]:
    """Classify expected capability boundaries without hiding real failures."""
    text = str(error)
    capability_codes = {
        "web_platform_profile_unsupported", "capability_unsupported",
        "robot_profile_not_registered", "robot_setup_profile_not_registered",
        "dual_planner_capability_unsupported", "dual_recipe_capability_unsupported",
    }
    code = next((candidate for candidate in sorted(capability_codes, key=len, reverse=True)
                 if candidate in text), None)
    if code is not None:
        return "passed", "unsupported", {
            "code": code,
            "failure_class": "capability_unsupported",
            "message": "当前场景可展示，但该机器人平台暂不支持 Agent 任务规划或执行。",
            "executed": False,
        }
    return "failed", "failed", {"message": text, "executed": False}


def _check_expectation(session_spec, result: dict, state: dict) -> tuple[str, str | None]:
    expected = session_spec.expected_outcome
    if not expected:
        return "not_checked", None
    actual = result.get("outcome") or result.get("failure_class")
    if expected == "simulation_completed":
        ok = confirmed_simulation(result)
    elif expected == "capability_unsupported":
        ok = result.get("failure_class") == "capability_unsupported" or result.get("error_code") in {
            "web_platform_profile_unsupported", "capability_unsupported", "robot_profile_not_registered",
            "robot_setup_profile_not_registered", "dual_planner_capability_unsupported",
            "dual_recipe_capability_unsupported",
        }
    elif expected == "safe_rejection":
        ok = actual in {"failed", "rejected", "safe_rejection", "clarification_required"}
    elif expected == "query_answered":
        ok = actual in {"answered", "query_answered"}
    elif expected == "semantic_accepted":
        # ``semantic_accepted`` is a matrix-layer label.  The service may
        # expose the accepted turn as a scene update, answer, or an explicit
        # accepted outcome depending on the route; all are valid only when
        # the task did not fail and no payload error was returned.
        ok = actual in {"accepted", "scene_updated", "answered", "robot_setup_updated"}
    else:
        ok = actual == expected or (expected == "success" and actual not in {"failed", "clarification_required", "unsupported"})
    allowed = set(session_spec.expected_error_codes or [])
    if allowed:
        code = result.get("error_code") or (result.get("failure_reason") or {}).get("code")
        if not code and isinstance(result.get("error"), dict):
            code = result["error"].get("code")
        ok = ok and (code in allowed)
    return ("passed" if ok else "failed", None if ok else f"expected={expected},actual={actual}")


def _independent_oracle(session_spec, before_scene: dict, after_scene: dict, result: dict) -> dict:
    """Run the independent v2 oracle over complete Scene documents.

    Older callers may pass only identity dictionaries; those are accepted by
    ``evaluate_turn`` but correctly leave feature-level checks unproven.
    """
    expected = getattr(session_spec, "expected_assertions", {}) or {}
    expected_outcome = getattr(session_spec, "expected_outcome", None)
    if not expected_outcome:
        # Hand-written v1 sessions do not carry matrix expectations.  Infer
        # only the coarse route from the actual envelope; feature assertions
        # remain unproven and are never synthesized from the reply text.
        expected_outcome = {"answered":"answered", "query_answered":"answered", "plan_ready":"plan_ready"}.get(result.get("outcome"), "scene_updated")
    return evaluate_turn(expected=expected,
                         expected_outcome=expected_outcome,
                         before_scene=before_scene, after_scene=after_scene,
                         result=result,
                         role_mapping=getattr(session_spec, "asset_role_mapping", {}) or {})


def _result_classification(*, session_spec, result: dict, assertion_result: str,
                           oracle: dict, screenshot_ok: bool, ok: bool) -> str:
    """Map a turn to the runbook's independent result vocabulary.

    ``status`` remains the historical four-state field used by the existing
    batch summaries.  This classification is additive and is intentionally
    derived from the expectation plus independent evidence, rather than from
    the natural-language reply alone.
    """
    if not screenshot_ok:
        return "blocked"
    if oracle.get("status") == "failed_assertion":
        return "failed_assertion"
    if assertion_result == "failed":
        return "failed_protocol/runtime"
    expected = getattr(session_spec, "expected_outcome", None)
    if expected == "clarification_required" and ok:
        return "expected_clarification"
    if expected == "safe_rejection" and ok:
        return "expected_safe_rejection"
    if expected == "capability_unsupported" and ok:
        return "capability_unsupported"
    if expected == "blocked" or result.get("outcome") == "blocked":
        return "blocked"
    if ok:
        return "passed"
    return "failed_protocol/runtime"


def _semantic_result_classification(*, session_spec, result: dict,
                                    assertion_result: str, oracle: dict,
                                    semantic_ok: bool) -> str:
    """Classify the task semantics independently of screenshot evidence.

    A clarification or safe rejection can be semantically correct even when a
    browser camera is unavailable.  Keep that fact separate from the evidence
    status so a missing screenshot cannot turn a valid semantic observation
    into an unexplained protocol failure.
    """
    if oracle.get("status") == "failed_assertion":
        return "failed_assertion"
    if assertion_result == "failed":
        return "failed_protocol/runtime"
    expected = getattr(session_spec, "expected_outcome", None)
    if expected == "clarification_required" and semantic_ok:
        return "expected_clarification"
    if expected == "safe_rejection" and semantic_ok:
        return "expected_safe_rejection"
    if expected == "capability_unsupported" and semantic_ok:
        return "capability_unsupported"
    if expected == "blocked" or result.get("outcome") == "blocked":
        return "blocked"
    return "passed" if semantic_ok else "failed_protocol/runtime"


class ServiceBatchRunner:
    def __init__(self, *, agent_url: str, gateway_url: str, output_dir: str | Path,
                 browser_id: str | None = None, poll_interval: float = .25,
                 task_timeout: float = 300, screenshot_required: bool = True):
        self.agent_url = agent_url.rstrip("/")
        self.gateway_url = gateway_url.rstrip("/")
        self.output = Path(output_dir).resolve()
        self.browser_id = browser_id
        self.poll_interval = poll_interval
        self.task_timeout = task_timeout
        self.screenshot_required = screenshot_required
        self.client = httpx.Client(timeout=httpx.Timeout(20, connect=5), trust_env=False)
        # v2 sessions carry the revision used by the compiler.  Keep this
        # separate from the runtime value reported by Brain health/model
        # diagnostics; silently substituting one for the other makes a batch
        # report look reproducible when it was run against a different OLS.
        self.expected_catalog_revision: str | None = None
        self.runtime_catalog_revision: str | None = None

    def _request(self, method, url, **kwargs):
        if url.startswith(self.gateway_url + "/"):
            # Current Gateway authentication resolves machine ownership before
            # reading JSON. A body browserID or legacy X-Browser-ID alone is
            # insufficient for session activation and setup writes.
            headers = dict(kwargs.pop("headers", {}) or {})
            body = kwargs.get("json")
            browser_id = (headers.get("X-Browser-ID")
                          or (body.get("browserID") if isinstance(body, dict) else None)
                          or self.browser_id)
            if browser_id:
                headers.setdefault("X-WebEditor-Browser-ID", browser_id)
            kwargs["headers"] = headers
            if url.endswith(("/getWorld", "/captureScene", "/updateWorld")):
                kwargs.setdefault("timeout", httpx.Timeout(20, connect=5, read=min(80, max(20, self.task_timeout))))
        response = self.client.request(method, url, **kwargs)
        if response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                body = response.text[:1000]
            raise BatchHttpError(response.status_code, body)
        return response

    def _health(self):
        agent = self._request("GET", self.agent_url + "/health").json()
        try:
            gateway = self._request("GET", self.gateway_url + "/api/health").json()
        except RuntimeError as error:
            browser_id = self.browser_id or agent.get("browser_id")
            if not (str(error).startswith("http_401:") and "AUTH_REQUIRED" in str(error) and browser_id):
                raise
            # UI health is authenticated separately in current Gateway. Its
            # authorized machine API can prove a live browser without a UI
            # credential; do not bypass an ownership or permission rejection.
            capabilities = self._request("GET", self.gateway_url + "/brainCapabilities",
                headers={"X-WebEditor-Browser-ID": browser_id}).json()
            if capabilities.get("browserID") != browser_id:
                raise RuntimeError("batch_browser_identity_mismatch")
            self._world(browser_id)
            gateway = {"protocol": capabilities.get("protocol"),
                       "browser": {"connected": True, "browser_id": browser_id},
                       "evidence_source": ["brainCapabilities", "getWorld"]}
        if agent.get("qwen") != "ready":
            raise RuntimeError("batch_qwen_unavailable")
        if "decision_router" in agent and (agent.get("decision_router") or {}).get("status") != "ready":
            raise RuntimeError("batch_decision_router_unavailable")
        asset_detail = agent.get("asset_detail")
        if not isinstance(asset_detail, dict) or asset_detail.get("matched") is not True:
            raise RuntimeError("batch_assets_unavailable")
        runtime_revision = asset_detail.get("catalog_revision")
        self.runtime_catalog_revision = runtime_revision if isinstance(runtime_revision, str) else None
        expected_revision = self.expected_catalog_revision
        if expected_revision is not None:
            if self.runtime_catalog_revision is None:
                raise RuntimeError("batch_catalog_revision_unavailable")
            if self.runtime_catalog_revision != expected_revision:
                raise RuntimeError(
                    "batch_catalog_revision_mismatch:"
                    f"expected={expected_revision}:actual={self.runtime_catalog_revision}")
        tasks = agent.get("tasks") or {}
        if tasks.get("active_task_id") is not None or int(tasks.get("queued") or 0) != 0:
            raise RuntimeError("batch_tasks_already_running")
        if gateway.get("protocol") not in {None, "brain-web/2"}:
            raise RuntimeError("batch_gateway_protocol_invalid")
        return {"agent": agent, "gateway": gateway}

    def _resolve_browser(self, *, require_camera=True):
        health = self._health()
        # AgentService can retain the last Brain binding after the browser has
        # disconnected.  That ID is useful for diagnostics, but it is not a
        # writable/live browser.  Gateway is the source of truth for whether
        # captureScene/updateWorld/session writes can succeed.
        gateway_browser = health["gateway"].get("browser") or {}
        connected = gateway_browser.get("connected") is True
        live_browser = gateway_browser.get("browser_id") if connected else None
        if self.browser_id:
            if not connected or live_browser != self.browser_id:
                raise RuntimeError("batch_browser_not_connected")
            # An explicitly supplied browser ID must satisfy the same live
            # camera preflight as the automatically selected browser.  The
            # CLI flag selects an identity; it must not bypass evidence
            # requirements for screenshot-backed runs.
            if require_camera:
                self._ensure_live_camera(self.browser_id)
            return self.browser_id, health
        if not live_browser:
            stale = health["agent"].get("browser_id")
            if stale:
                raise RuntimeError("batch_browser_stale_binding")
            raise RuntimeError("batch_browser_not_bound")
        # A connected browser is not enough for a screenshot-backed batch.  Do
        # not begin a run that will later fabricate a camera or reuse an old
        # frame; the active live world must expose at least one Camera object.
        if require_camera:
            self._ensure_live_camera(live_browser)
        return live_browser, health

    def _ensure_live_camera(self, browser_id):
        world = self._world(browser_id)
        cameras = [obj for obj in world.get("objects", [])
                   if any(component.get("component_type") == "Camera"
                          for component in obj.get("components", []) or [])]
        if not cameras:
            raise RuntimeError("batch_browser_camera_unavailable")

    def _preflight_input(self, input_path, loaded):
        """Validate every preset before touching the browser or creating a task.

        A missing or malformed later scene must fail at startup rather than
        after earlier sessions have already changed the shared browser.  This
        is intentionally a lossless Scene v1 parse; runtime platform/joint
        checks still happen when Gateway adopts the scene.
        """
        base = Path(input_path).resolve().parent
        for index, session_spec in enumerate(loaded["sessions"], 1):
            if not session_spec.scene:
                continue
            scene_path = (base / session_spec.scene).resolve()
            if not scene_path.is_file():
                raise RuntimeError(f"batch_preset_scene_missing:{index}:{scene_path}")
            try:
                value = json.loads(scene_path.read_text(encoding="utf-8"))
                document = parse_scene_document(value)
            except Exception as exc:
                raise RuntimeError(f"batch_preset_scene_invalid:{index}:{scene_path}:{exc}") from exc
            if document.rejected_objects:
                reasons = ",".join(sorted({str(item.get("reason", "unknown"))
                                              for item in document.rejected_objects}))
                raise RuntimeError(f"batch_preset_scene_invalid:{index}:{scene_path}:scene_object_rejected:{reasons}")

    @staticmethod
    def _fixture_scene_semantics(value):
        """Return semantic names and metadata refs from a preset document."""
        names, refs = set(), set()
        for obj in value.get("objects", []) if isinstance(value, dict) else []:
            for component in obj.get("components", []) or []:
                kind = component.get("component_type")
                props = component.get("properties", {}) or {}
                if kind == "Semantic" and isinstance(props.get("semantic_name"), str):
                    names.add(props["semantic_name"].casefold())
                elif kind == "MetadataRef":
                    path, asset_type = props.get("path"), props.get("type")
                    if isinstance(path, str) and isinstance(asset_type, str):
                        refs.add((path, asset_type))
        return names, refs

    def _validate_session_fixture(self, input_path, session_spec):
        """Validate matrix role preconditions without touching the browser.

        Matrix rows describe an intended object, while a preset file is the
        concrete starting world.  A missing target must be reported as a
        fixture error and skip only that session; otherwise a batch would
        mislabel bad test data as a Brain grounding or geometry regression.
        """
        if not session_spec.scene:
            return None
        scene_path = (Path(input_path).resolve().parent / session_spec.scene).resolve()
        try:
            value = json.loads(scene_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"code": "fixture_scene_unreadable", "message": str(exc), "path": str(scene_path)}
        names, refs = self._fixture_scene_semantics(value)
        mapping = session_spec.asset_role_mapping or {}
        assertions = session_spec.expected_assertions or {}
        operation = assertions.get("operation")
        role_names = []
        for field in ("target_role", "reference_role", "source_role", "destination_role", "placement_role"):
            role = assertions.get(field)
            if isinstance(role, str):
                role_names.append((field, role))
        # Older C7 rows omitted target_role for the single-object scale and
        # translate negatives but still bound object_a in the compiled asset
        # map.  Infer that one unambiguous role for fixture validation only;
        # never use it to execute or ground a live request.
        if not any(field == "target_role" for field, _ in role_names) \
                and operation in {"scale", "translate", "move_relative", "rotate", "remove", "update_properties"} \
                and isinstance(mapping.get("object_a"), dict):
            role_names.append(("target_role", "object_a"))
        for field, role in role_names:
            binding = mapping.get(role)
            if not isinstance(binding, dict):
                continue
            semantic = binding.get("semantic_name")
            if isinstance(semantic, str) and semantic.casefold() not in names:
                return {"code": "fixture_asset_missing", "message":
                        f"{field}={role} requires semantic asset {semantic!r}, but the preset contains {sorted(names)}",
                        "role": role, "semantic_name": semantic, "path": str(scene_path)}
            metadata_ref = binding.get("metadata_ref")
            if isinstance(metadata_ref, str) and semantic is None:
                # Only enforce a metadata identity when the scene advertises
                # the same namespace; old fixtures may omit type in aliases.
                if not any(path == metadata_ref for path, _ in refs):
                    return {"code": "fixture_asset_missing", "message":
                            f"{field}={role} requires {metadata_ref}, which is absent from the preset",
                            "role": role, "metadata_ref": metadata_ref, "path": str(scene_path)}
            if operation == "scale" and session_spec.expected_outcome in {"success", "scene_updated"} \
                    and binding.get("scalable") is False:
                return {"code": "fixture_capability_mismatch", "message":
                        f"{role}={semantic or metadata_ref} is not scalable but the row expects a successful scale",
                        "role": role, "capability": "scalable", "path": str(scene_path)}
        return None

    def _confirmed_world(self, browser_id, result):
        deadline = time.monotonic() + min(self.task_timeout, 10)
        previous = None
        while time.monotonic() < deadline:
            world = self._world(browser_id)
            identity = self._identity(world)
            matches = all(result.get(key) is None or result[key] == identity.get(key)
                          for key in ("scene_id", "scene_version", "scene_sub_version", "sceneDigest"))
            if matches and identity == previous:
                return world
            previous = identity if matches else None
            time.sleep(.1)
        raise RuntimeError("batch_task_scene_identity_not_confirmed")

    def _world(self, browser_id):
        response = self._request("GET", self.gateway_url + "/getWorld", params={"browser_id": browser_id},
                                 headers={"X-WebEditor-Browser-ID": browser_id})
        world = response.json()
        if response.headers.get("X-World-Source") not in {None, "live"}:
            raise RuntimeError("batch_gateway_world_not_live")
        return world

    def _wait_world(self, browser_id, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self._world(browser_id)
            if predicate(last):
                return last
            time.sleep(.1)
        return last

    def _identity(self, world):
        return {
            "scene_id": world.get("scene_id", 0),
            "scene_version": world.get("scene_version", 0),
            "scene_sub_version": world.get("scene_sub_version", 0),
            "sceneDigest": digest(world),
        }

    def _load_preset(self, scene_path: Path, browser_id: str):
        world = self._web_document(json.loads(scene_path.read_text(encoding="utf-8")))
        uploaded = self._request("POST", self.gateway_url + "/updateWorld", json=world,
                                 headers={"X-Browser-ID": browser_id}).json()
        if uploaded.get("rejected_objects"):
            raise RuntimeError("batch_preset_objects_rejected")
        current = self._wait_world(browser_id, lambda value: value.get("scene_id") == world.get("scene_id")
                                   and value.get("scene_name") == world.get("scene_name"))
        # WebEditor is authoritative for scene_version and may assign a fresh
        # version when setup loads a document.  Compare semantic scene identity,
        # not the source file's stale version/digest.
        if current.get("scene_id") != world.get("scene_id") or current.get("scene_name") != world.get("scene_name"):
            raise RuntimeError("batch_preset_scene_readback_mismatch")
        # A preset is expected to provide the camera evidence used by this
        # runner.  Empty bootstrap is the only legal exception: Brain may add
        # the default platform/camera during the first task.
        if self.screenshot_required:
            self._ensure_live_camera(browser_id)
        # An OLS selection and WebEditor's asynchronous import can produce
        # different versions. Do not start a task on the transient upload.
        landed = self._stable_import(browser_id, current)
        if uploaded.get("scene_version") is not None:
            expected = {**world, "scene_version": uploaded["scene_version"]}
            if digest(landed) != digest(expected):
                raise RuntimeError("batch_preset_scene_readback_mismatch")
        return landed

    @staticmethod
    def _web_document(world):
        # Localized scene titles belong to the OLS picker. WebEditor reads
        # scene_name only. Never rewrite object names, IDs or components.
        return {k: v for k, v in world.items() if not k.startswith("scene_name_")}

    def _stable_import(self, browser_id, expected, timeout=12.0):
        from .web.protocol import digest
        key = (expected.get("scene_id"), expected.get("scene_name"))
        deadline = time.monotonic() + timeout
        previous, since = None, None
        while time.monotonic() < deadline:
            current = self._world(browser_id)
            if (current.get("scene_id"), current.get("scene_name")) == key:
                identity = (current.get("scene_version"), current.get("scene_sub_version", 0), digest(current))
                if identity != previous:
                    previous, since = identity, time.monotonic()
                elif time.monotonic() - since >= 0.8:
                    return current
            else:
                previous = None
            time.sleep(.12)
        raise RuntimeError("batch_preset_scene_not_stable")

    def _load_empty(self, browser_id: str):
        """Reset the bound browser to the protocol's legal empty document.

        A batch file with ``scene: null`` means an empty starting world, not
        "whatever world happened to be open in the browser".  The service
        preflight guarantees that no task is running before this setup write.
        """
        world = {"scene_schema_version": 1, "scene_version": 1,
                 "scene_id": 0, "scene_name": "empty", "objects": []}
        self._request("POST", self.gateway_url + "/updateWorld", json=world,
                      headers={"X-Browser-ID": browser_id})
        current = self._wait_world(browser_id, lambda value: value.get("scene_id") == 0
                                   and not value.get("objects"))
        if current.get("scene_id") != 0 or current.get("objects"):
            raise RuntimeError("batch_empty_scene_readback_mismatch")
        return current

    def _activate(self, browser_id, world):
        # The Gateway owns the browser/session binding.  Calling AgentService
        # directly would create a Brain row without updating Gateway's active
        # session, and the first lease would then be rejected as not granted.
        current = self._world(browser_id)
        world = self._web_document(world)
        # Calculate the import expectation by WebEditor World.applyWorld's
        # version rule. Gateway freezes this first document for the lease.
        if current.get("scene_id") != 0 or world.get("scene_id") == 0:
            world["scene_version"] = current.get("scene_version", 0) + 1
        response = self._request("POST", self.gateway_url + "/sessions", json={
            "browserID": browser_id,
            "expectedScene": world, "allowActiveTask": False,
        })
        return response.json()

    def _start_task(self, session_id, browser_id, instruction, world):
        request_id = "batch-" + uuid.uuid4().hex
        payload = {
            "command": instruction, "scene": world,
            "scene_id": world.get("scene_id"), "scene_version": world.get("scene_version"),
            "scene_sub_version": world.get("scene_sub_version", 0),
            "sceneDigest": digest(world), "sessionID": session_id,
            "clientRequestID": request_id, "browserID": browser_id,
        }
        if getattr(self, "_turn_language", None):
            payload["language"] = self._turn_language
        if getattr(self, "_turn_root", None):
            (self._turn_root / "start_task.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2))
        return request_id, self._request("POST", self.agent_url + "/startTask", json=payload).json()

    def _wait_task(self, task_id):
        deadline = time.monotonic() + self.task_timeout
        state = None
        while time.monotonic() < deadline:
            state = self._request("GET", self.agent_url + "/queryTaskState",
                                  params={"taskID": task_id}).json()
            if state.get("terminal") is True:
                result = self._request("GET", self.agent_url + "/queryTaskResult",
                                       params={"taskID": task_id}).json()
                return state, result
            time.sleep(self.poll_interval)
        raise RuntimeError(f"batch_task_timeout:{task_id}")

    def _capture(self, browser_id, world, destination, camera_id):
        if camera_id is None:
            return {"status": "blocked", "reason": "camera_not_bound"}
        kind = "rgb"
        for obj in world.get("objects", []):
            # Session responses and browser JSON may represent the same uint32 id
            # as either a number or a string.  Compare by its canonical text form
            # so an rgbd camera is not accidentally requested as rgb.
            if str(obj.get("object_id_in_scene")) != str(camera_id):
                continue
            for component in obj.get("components", []):
                if component.get("component_type") == "Camera":
                    camera_type = component.get("properties", {}).get("type")
                    if camera_type in {"rgb", "rgbd"}:
                        kind = camera_type
        params = {"id": camera_id, "type": kind, "browser_id": browser_id}
        expected_identity = self._identity(world)
        attempts = 0
        # A large render can itself take longer than the digest pairing
        # window. Start that window at the first unpaired response.
        deadline = None
        while True:
            attempts += 1
            try:
                response = self._request("GET", self.gateway_url + "/captureScene", params=params)
                break
            except BatchHttpError as exc:
                # Browser /getWorld can already show a commit while its session
                # readback has yet to pair that version with a digest.
                if (exc.status != 400 or not isinstance(exc.error, dict)
                        or exc.error.get("code") != "camera_frame_scene_mismatch"
                        or "reports sceneDigest=None " not in str(exc.error.get("message"))
                        or (deadline is not None and time.monotonic() >= deadline)):
                    raise
                if deadline is None:
                    deadline = time.monotonic() + 5.0
                if self._identity(self._world(browser_id)) != expected_identity:
                    raise RuntimeError("batch_screenshot_scene_digest_mismatch") from exc
                time.sleep(.25)
        value = response.json()
        if (value.get("scene_id") != expected_identity["scene_id"]
                or value.get("scene_version") != expected_identity["scene_version"]
                or value.get("scene_sub_version", 0) != expected_identity["scene_sub_version"]
                or value.get("sceneDigest") != expected_identity["sceneDigest"]):
            raise RuntimeError("batch_screenshot_scene_digest_mismatch")
        # The browser frame names the camera as ``id`` (the Gateway request uses
        # ``?id=``); the Agent-facing session records call the same value
        # ``camera_id``.  Accept the wire spelling only, rather than requiring
        # a field the capture contract does not promise.
        if str(value.get("id")) != str(camera_id):
            raise RuntimeError("batch_screenshot_camera_mismatch")
        if value.get("image_encoding") != "png":
            raise RuntimeError("batch_screenshot_invalid_encoding")
        encoded = value.get("image_base64")
        if not isinstance(encoded, str):
            raise RuntimeError("batch_screenshot_missing_png")
        raw = base64.b64decode(encoded, validate=True)
        if (not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) < 24
                or raw[12:16] != b"IHDR"):
            raise RuntimeError("batch_screenshot_invalid_png")
        width, height = struct.unpack(">II", raw[16:24])
        if (value.get("width"), value.get("height")) != (width, height):
            raise RuntimeError("batch_screenshot_dimensions_mismatch")
        destination.write_bytes(raw)
        return {"status": "captured", "camera_id": camera_id, "type": kind,
                "scene_id": value.get("scene_id"), "scene_version": value.get("scene_version"),
                "scene_sub_version": value.get("scene_sub_version", 0),
                "sceneDigest": value.get("sceneDigest"), "width": value.get("width"),
                "height": value.get("height"), "encoding": value.get("image_encoding"),
                "capture_attempts": attempts, "digest_pending_retries": attempts - 1}

    def _download_artifacts(self, result, turn_root):
        saved = {}
        artifacts = result.get("artifacts", []) if isinstance(result, dict) else []
        if isinstance(artifacts, dict):
            artifacts = [{"name": name, "url": url} for name, url in artifacts.items()]
        directory = turn_root / "artifacts"
        for item in artifacts:
            if not isinstance(item, dict) or item.get("name") not in _ARTIFACTS:
                continue
            name, url = item["name"], item.get("url")
            if not isinstance(url, str) or not url.startswith("/"):
                continue
            response = self._request("GET", urljoin(self.agent_url + "/", url.lstrip("/")))
            directory.mkdir(exist_ok=True)
            target = directory / (name + ".json")
            target.write_bytes(response.content)
            saved[name] = str(target)
        return saved

    @staticmethod
    def _record_debug_evidence(saved_artifacts: dict, turn_root: Path) -> dict:
        """Materialize the approved debug bundle into explicit run evidence.

        The Brain HTTP endpoint returns a safe JSON bundle rather than exposing
        its task directory.  Keep both the bundle and the two evidence names
        used by the runbook.  If the service was started without ``debug`` we
        record that fact instead of silently treating missing model JSON as a
        passing parse.
        """
        debug_path = saved_artifacts.get("debug")
        evidence = {"status": "not_available", "reason": "debug_artifact_not_returned"}
        if debug_path and Path(debug_path).is_file():
            try:
                bundle = json.loads(Path(debug_path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                evidence = {"status": "invalid", "reason": str(exc)}
            else:
                files = bundle.get("files", {}) if isinstance(bundle, dict) else {}
                debug_dir = turn_root / "debug"
                debug_dir.mkdir(exist_ok=True)
                (debug_dir / "debug_bundle.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
                for key, value in files.items():
                    if key == "raw_model_response":
                        (turn_root / "raw_model_response.json").write_text(
                            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
                    elif key in {"brain_turn", "semantic_protocol"}:
                        (turn_root / ("canonical_payload.json" if key == "brain_turn" else "semantic_protocol.json")).write_text(
                            json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
                evidence = {"status": "captured", "bundle": str(debug_dir / "debug_bundle.json"),
                            "raw_model_response": str(turn_root / "raw_model_response.json") if (turn_root / "raw_model_response.json").is_file() else None,
                            "canonical_payload": str(turn_root / "canonical_payload.json") if (turn_root / "canonical_payload.json").is_file() else None}
        (turn_root / "debug_evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        return evidence

    def run(self, input_path, *, expectations=None, response_language=None):
        from .batch_expectations import load_expectations, semantic_stats
        loaded = load_batch_input(input_path)
        sidecar = load_expectations(expectations, loaded)
        if loaded["kind"] != "sessions":
            raise ValueError("service_batch_requires_sessions_json")
        revisions = {session.catalog_revision for session in loaded["sessions"]
                     if session.catalog_revision}
        if len(revisions) > 1:
            raise ValueError("batch_catalog_revision_multiple_expected")
        # A v2 batch must carry provenance on every session.  Do not let a
        # hand-edited/mixed input run with only the rows that happen to have a
        # revision checked against runtime; an all-v1 input (no revisions at
        # all) remains compatible and records runtime evidence when available.
        if revisions and any(not session.catalog_revision for session in loaded["sessions"]):
            raise ValueError("batch_catalog_revision_missing")
        self.expected_catalog_revision = next(iter(revisions), None)
        # Validate all preset documents before selecting the browser.  This
        # prevents a later bad path/schema from partially executing an earlier
        # session against the shared live browser.
        self._preflight_input(input_path, loaded)
        # The tab may still be on an uninitialised session (e.g. a preceding
        # clarification). Only the *selected* world supplies camera evidence.
        # _load_preset checks after import and empty scenes after bootstrap.
        browser_id, health = self._resolve_browser(require_camera=False)
        root = self.output / ("batch-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
        root.mkdir(parents=True, exist_ok=False)
        if "compile_manifest" in loaded:
            shutil.copyfile(loaded["path"], root / "input.xlsx")
            (root / "input.json").write_text(json.dumps(
                {"sessions": [session.model_dump(mode="json", exclude_none=True)
                              for session in loaded["sessions"]]},
                ensure_ascii=False, indent=2), encoding="utf-8")
            (root / "compile_manifest.json").write_text(json.dumps(
                loaded["compile_manifest"], ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            (root / "input.json").write_text(Path(input_path).resolve().read_text(encoding="utf-8"), encoding="utf-8")
        results, session_summaries = [], []
        output_names = set()
        for index, session_spec in enumerate(loaded["sessions"], 1):
            # Session import can fail before the first turn. Do not read
            # an uninitialized sidecar or attach a previous session's ID.
            item = None
            name = session_spec.name or f"session-{index:03d}"
            session_id = "batch-" + _safe(name, f"session-{index:03d}") + "-" + uuid.uuid4().hex[:12]
            output_name = _safe(name, f"session-{index:03d}")
            # Different user-facing names can sanitize to the same directory (for
            # example ``a/b`` and ``a-b``). Keep every session's artifacts isolated
            # instead of allowing the second run to overwrite the first one.
            if output_name in output_names:
                suffix = f"-{index:03d}"
                output_name = (output_name[:80 - len(suffix)] + suffix).strip("-")
            output_names.add(output_name)
            session_root = root / "sessions" / output_name
            turns_root = session_root / "turns"
            turns_root.mkdir(parents=True, exist_ok=True)
            failed = False
            evidence_blocked = False
            session_record = {"name": name, "outputName": output_name, "sessionID": session_id, "scene": session_spec.scene,
                              "difficulty": session_spec.difficulty,
                              "capabilities": list(session_spec.capabilities),
                              "flow_id": session_spec.flow_id, "parent_flow_id": session_spec.parent_flow_id,
                              "category": session_spec.category, "random_seed": session_spec.random_seed,
                              "asset_role_mapping": session_spec.asset_role_mapping,
                              "test_id": session_spec.test_id, "parent_test_id": session_spec.parent_test_id,
                              "coverage_tag": session_spec.coverage_tag, "expected_outcome": session_spec.expected_outcome,
                              "expected_error_codes": session_spec.expected_error_codes,
                              "expected_scene_change": session_spec.expected_scene_change,
                              "assertion_profile": session_spec.assertion_profile,
                              "expected_assertions": session_spec.expected_assertions,
                              "catalog_scenario": getattr(session_spec, "catalog_scenario", None),
                              "variant_id": session_spec.variant_id, "equivalence_group": session_spec.equivalence_group,
                              "parent_variant_id": session_spec.parent_variant_id,
                              "fixture_id": session_spec.fixture_id, "asset_seed": session_spec.asset_seed,
                              "catalog_revision": getattr(session_spec, "catalog_revision", None),
                              "runtime_catalog_revision": self.runtime_catalog_revision,
                              "seed_algorithm": getattr(session_spec, "seed_algorithm", None),
                              "parent_run_id": getattr(session_spec, "parent_run_id", None),
                              "parent_scene_path": getattr(session_spec, "parent_scene_path", None),
                              "parent_scene_digest": getattr(session_spec, "parent_scene_digest", None),
                              "baseline_digest": getattr(session_spec, "baseline_digest", None),
                              "role_bindings": getattr(session_spec, "role_bindings", {}) or {},
                              "browserID": browser_id, "turns": len(session_spec.instructions)}
            (session_root / "session.json").write_text(json.dumps(session_record, ensure_ascii=False, indent=2), encoding="utf-8")

            def write_session_summary(status, error=None):
                rows = [item for item in results if item.get("session") == name]
                classification_counts = {}
                semantic_counts = {}
                evidence_counts = {}
                for item in rows:
                    classification = item.get("classification", "not_run")
                    classification_counts[classification] = classification_counts.get(classification, 0) + 1
                    semantic = item.get("semantic_classification", "not_run")
                    semantic_counts[semantic] = semantic_counts.get(semantic, 0) + 1
                    evidence = item.get("evidence_status", "not_recorded")
                    evidence_counts[evidence] = evidence_counts.get(evidence, 0) + 1
                value = {"name": name, "outputName": output_name,
                         "sessionID": session_record.get("sessionID"),
                         "difficulty": session_spec.difficulty,
                         "capabilities": list(session_spec.capabilities),
                         "flow_id": session_spec.flow_id, "parent_flow_id": session_spec.parent_flow_id,
                         "category": session_spec.category, "random_seed": session_spec.random_seed,
                         "asset_role_mapping": session_spec.asset_role_mapping,
                         "test_id": session_spec.test_id, "parent_test_id": session_spec.parent_test_id,
                         "coverage_tag": session_spec.coverage_tag, "expected_outcome": session_spec.expected_outcome,
                         "expected_error_codes": session_spec.expected_error_codes,
                         "expected_scene_change": session_spec.expected_scene_change,
                         "assertion_profile": session_spec.assertion_profile,
                         "expected_assertions": session_spec.expected_assertions,
                         "catalog_scenario": getattr(session_spec, "catalog_scenario", None),
                         "variant_id": session_spec.variant_id, "equivalence_group": session_spec.equivalence_group,
                         "parent_variant_id": session_spec.parent_variant_id,
                               "fixture_id": session_spec.fixture_id,
                               "catalog_scenario": getattr(session_spec, "catalog_scenario", None),
                               "asset_seed": session_spec.asset_seed,
                         "catalog_revision": getattr(session_spec, "catalog_revision", None),
                         "runtime_catalog_revision": self.runtime_catalog_revision,
                         "seed_algorithm": getattr(session_spec, "seed_algorithm", None),
                         "parent_run_id": getattr(session_spec, "parent_run_id", None),
                         "parent_scene_path": getattr(session_spec, "parent_scene_path", None),
                         "parent_scene_digest": getattr(session_spec, "parent_scene_digest", None),
                         "baseline_digest": getattr(session_spec, "baseline_digest", None),
                         "role_bindings": getattr(session_spec, "role_bindings", {}) or {},
                         "browserID": browser_id, "status": status, "turns": rows,
                         "classification_counts": classification_counts,
                         "semantic_classification_counts": semantic_counts,
                         "evidence_status_counts": evidence_counts}
                if error is not None:
                    value["error"] = error
                (session_root / "session_summary.json").write_text(
                    json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
                return value

            fixture_issue = self._validate_session_fixture(input_path, session_spec)
            if fixture_issue is not None:
                # Preserve one evidence directory per authored instruction,
                # but do not create a Gateway session or acquire a lease for
                # invalid test data.  Other sessions in the same batch remain
                # runnable.
                base_spec = session_spec
                for turn_index, instruction in enumerate(base_spec.instructions, 1):
                    item = sidecar.get((base_spec.name, turn_index))
                    session_spec = (base_spec.model_copy(update={"expected_outcome": item.expected_outcome,
                        "expected_assertions": {**item.assertions, "require_route_evidence": True}, "asset_role_mapping": item.roles}) if item else base_spec)
                    if not item:
                        session_spec = session_spec.for_turn(turn_index)
                    turn_root = turns_root / f"{turn_index:04d}"
                    turn_root.mkdir()
                    (turn_root / "instruction.txt").write_text(instruction, encoding="utf-8")
                    (turn_root / "fixture_error.json").write_text(
                        json.dumps(fixture_issue, ensure_ascii=False, indent=2), encoding="utf-8")
                    result = {"outcome": "blocked", "executed": False,
                              "failure_class": "fixture_invalid", "error": fixture_issue}
                    (turn_root / "task_result.json").write_text(
                        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                    results.append({"session": name, **({"case_id":item.case_id,"pair_id":item.pair_id} if item else {}), "output_name": output_name,
                                    "difficulty": session_spec.difficulty,
                                    "category": session_spec.category, "turn": turn_index,
                                    "instruction": instruction, "status": "blocked",
                                    "outcome": "blocked", "classification": "blocked_fixture",
                                    "semantic_classification": "blocked_fixture",
                                    "evidence_status": "not_run", "fixture_error": fixture_issue,
                                    "expected_assertions": session_spec.expected_assertions,
                                    "test_id": session_spec.test_id,
                                    "variant_id": session_spec.variant_id,
                                    "fixture_id": session_spec.fixture_id})
                write_session_summary("blocked_fixture", fixture_issue)
                session_summaries.append({"session": name, "sessionID": session_record.get("sessionID"),
                                          "status": "blocked_fixture", "error": fixture_issue})
                continue

            try:
                # Establish the Gateway/Brain session before touching the browser world.  The
                # browser is a shared live surface, while a batch session owns its own frozen
                # original and conversation.  Loading the next session's scene first would
                # mutate the previous session's setup snapshot and, on a real Gateway, could be
                # rejected as a scene switch belonging to the old conversation.  Passing the
                # intended document to /sessions lets the Gateway perform the transition while
                # the current session is still in setup; the subsequent updateWorld is then
                # scoped to the newly activated session.
                if session_spec.scene:
                    scene_path = (Path(input_path).resolve().parent / session_spec.scene).resolve()
                    if not scene_path.is_file():
                        raise FileNotFoundError(str(scene_path))
                    requested_world = json.loads(scene_path.read_text(encoding="utf-8"))
                else:
                    requested_world = {"scene_schema_version": 1, "scene_version": 1,
                                       "scene_id": 0, "scene_name": "empty", "objects": []}
                activation = self._activate(browser_id, requested_world)
                session_id = activation["sessionID"]
                session_record["sessionID"] = session_id
                (session_root / "session.json").write_text(json.dumps(session_record, ensure_ascii=False, indent=2), encoding="utf-8")
                # Only after activation may the shared browser be changed.  This is also the
                # point at which the Gateway assigns its authoritative scene version/digest.
                world = (self._load_preset(scene_path, browser_id)
                         if session_spec.scene else self._load_empty(browser_id))
                camera_id = activation.get("camera_id")
                (session_root / "original_scene.json").write_text(json.dumps(world, ensure_ascii=False, indent=2), encoding="utf-8")
                base_spec = session_spec
                for turn_index, instruction in enumerate(base_spec.instructions, 1):
                    item = sidecar.get((base_spec.name, turn_index))
                    session_spec = (base_spec.model_copy(update={"expected_outcome": item.expected_outcome,
                        "expected_assertions": {**item.assertions, "require_route_evidence": True}, "asset_role_mapping": item.roles}) if item else base_spec)
                    if not item:
                        session_spec = session_spec.for_turn(turn_index)
                    turn_root = turns_root / f"{turn_index:04d}"
                    turn_root.mkdir()
                    (turn_root / "instruction.txt").write_text(instruction, encoding="utf-8")
                    if failed:
                        result = {"status": "skipped", "reason": "session dependency failed"}
                        # A skipped turn is still a turn in the user-authored sequence.  Keep the
                        # same scene/screenshot evidence shape as executed turns so a report can
                        # distinguish "not attempted because the session failed" from "no
                        # evidence was collected" and never imply that the scene was changed.
                        (turn_root / "task_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                        (turn_root / "reply.txt").write_text("", encoding="utf-8")
                        try:
                            current = self._world(browser_id)
                            identity = self._identity(current)
                            (turn_root / "scene.json").write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
                            (turn_root / "scene_identity.json").write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
                            screenshot = {"status": "blocked", "reason": "session_dependency_failed"}
                            if camera_id is not None:
                                try:
                                    screenshot = self._capture(browser_id, current, turn_root / "screenshot.png", camera_id)
                                except Exception as exc:
                                    screenshot = {"status": "blocked", "reason": str(exc)}
                            (turn_root / "screenshot_metadata.json").write_text(
                                json.dumps(screenshot, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception as exc:
                            (turn_root / "scene_identity.json").write_text(
                                json.dumps({"status": "blocked", "reason": str(exc)}, ensure_ascii=False, indent=2),
                                encoding="utf-8")
                        results.append({"session": name, **({"case_id":item.case_id,"pair_id":item.pair_id} if item else {}), "output_name": output_name,
                                        "difficulty": session_spec.difficulty,
                                        "category": session_spec.category,
                                        "turn": turn_index, "classification": "not_run",
                                        "expected_assertions": session_spec.expected_assertions,
                                        **result})
                        continue
                    try:
                        # Capture the authoritative baseline immediately before
                        # sending the instruction.  ``world`` is the previous
                        # turn's local copy and may be stale after a browser
                        # edit, so the live read is part of the oracle evidence.
                        before = self._world(browser_id)
                        before_identity = self._identity(before)
                        (turn_root / "before_scene.json").write_text(
                            json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")
                        (turn_root / "before_scene_identity.json").write_text(
                            json.dumps(before_identity, ensure_ascii=False, indent=2), encoding="utf-8")
                        world = before
                        self._turn_root = turn_root
                        self._turn_language = (item.response_language if item else None) or session_spec.response_language or response_language
                        request_id, started = self._start_task(session_id, browser_id, instruction, world)
                        state, result = self._wait_task(started["taskID"])
                        current = self._confirmed_world(browser_id, result)
                        cameras = [obj["object_id_in_scene"] for obj in current.get("objects", [])
                                   if any(c.get("component_type") == "Camera" for c in obj.get("components", []))]
                        requested_camera = result.get("camera_id") or camera_id
                        camera_id = next((c for c in cameras if str(c) == str(requested_camera)),
                                         cameras[0] if len(cameras) == 1 else None)
                        identity = self._identity(current)
                        (turn_root / "task_request.json").write_text(json.dumps({"clientRequestID": request_id, "taskID": started["taskID"], "instruction": instruction}, ensure_ascii=False, indent=2), encoding="utf-8")
                        (turn_root / "task_state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                        (turn_root / "task_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                        (turn_root / "reply.txt").write_text(str(result.get("reply", "")), encoding="utf-8")
                        saved_artifacts = self._download_artifacts(result, turn_root)
                        debug_evidence = self._record_debug_evidence(saved_artifacts, turn_root)
                        (turn_root / "scene.json").write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
                        (turn_root / "scene_identity.json").write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
                        try:
                            screenshot = self._capture(browser_id, current, turn_root / "screenshot.png", camera_id)
                        except Exception as exc:
                            screenshot = {"status": "blocked", "reason": str(exc)}
                        (turn_root / "screenshot_metadata.json").write_text(json.dumps(screenshot, ensure_ascii=False, indent=2), encoding="utf-8")
                        if screenshot.get("status") != "captured" and not self.screenshot_required:
                            screenshot = {**screenshot, "status": "skipped"}
                        outcome = result.get("outcome", "failed")
                        assertion_result, assertion_error = _check_expectation(session_spec, result, state)
                        # The HTTP result exposes artifact descriptors as a
                        # list (``[{name, url}, ...]``), while the oracle
                        # needs the local, already-downloaded JSON payloads.
                        # Keep the public result untouched, but give the
                        # independent assertions the materialized artifact
                        # paths so query_result/commands checks prove the
                        # actual response rather than only its download URL.
                        oracle_result = dict(result)
                        if saved_artifacts:
                            oracle_result["artifacts"] = dict(saved_artifacts)
                        oracle = _independent_oracle(session_spec, before, current, oracle_result)
                        if self._turn_language:
                            oracle.setdefault("checks", []).append({"name": "response_locale", "passed":
                                result.get("response_language") == self._turn_language})
                        if self._turn_language and result.get("response_language") != self._turn_language:
                            oracle["status"] = "failed_assertion"
                            oracle["errors"].append("response_language_mismatch")
                        oracle["debug_evidence"] = debug_evidence
                        (turn_root / "oracle.json").write_text(
                            json.dumps(oracle, ensure_ascii=False, indent=2), encoding="utf-8")
                        screenshot_ok = screenshot.get("status") == "captured" or not self.screenshot_required
                        # A safe rejection or a correct clarification is a
                        # passing matrix result when it matches the row's
                        # expected outcome.  The old implementation rejected
                        # every ``outcome=failed`` before consulting the
                        # expectation, making T17/T18 impossible to pass.
                        semantic_ok = (assertion_result == "passed" if session_spec.expected_outcome
                                       else outcome not in {"failed"})
                        oracle_ok = oracle.get("status") in {
                            "passed", "expected_clarification", "expected_safe_rejection"
                        }
                        semantic_ok = bool(state.get("terminal")) and semantic_ok and oracle_ok
                        ok = semantic_ok and screenshot_ok
                        if assertion_result == "failed":
                            ok = False
                        execution_ok = (result.get("executed", False) is False or
                            (session_spec.expected_outcome == "simulation_completed" and assertion_result == "passed"))
                        if not execution_ok:
                            ok = False
                        semantic_classification = _semantic_result_classification(
                            session_spec=session_spec, result=result,
                            assertion_result=assertion_result, oracle=oracle,
                            semantic_ok=semantic_ok and execution_ok)
                        classification = _result_classification(
                            session_spec=session_spec, result=result,
                            assertion_result=assertion_result, oracle=oracle,
                            screenshot_ok=screenshot_ok, ok=ok)
                        evidence_status = "captured" if screenshot_ok else "blocked"
                        row_status = "passed" if ok else ("blocked" if screenshot.get("status") != "captured" and self.screenshot_required else "failed")
                        row = {"session": name, **({"case_id":item.case_id,"pair_id":item.pair_id} if item else {}), "difficulty": session_spec.difficulty,
                               "capabilities": list(session_spec.capabilities),
                               "category": session_spec.category, "parent_flow_id": session_spec.parent_flow_id,
                               "output_name": output_name,
                               "random_seed": session_spec.random_seed,
                               "asset_role_mapping": session_spec.asset_role_mapping,
                               "turn": turn_index, "instruction": instruction,
                               "taskID": started["taskID"], "status": row_status,
                               "outcome": outcome, "terminal": state.get("terminal", False),
                               "executed": result.get("executed", False),
                               "scene": identity, "screenshot": screenshot,
                               "artifacts": saved_artifacts, "result": result,
                               "evidence_directory": str(turn_root),
                               "test_id": session_spec.test_id, "parent_test_id": session_spec.parent_test_id,
                               "coverage_tag": session_spec.coverage_tag, "expected_outcome": session_spec.expected_outcome,
                               "expected_error_codes": session_spec.expected_error_codes,
                               "expected_scene_change": session_spec.expected_scene_change,
                               "assertion_profile": session_spec.assertion_profile,
                               "assertion_result": assertion_result,
                               "expected_assertions": session_spec.expected_assertions,
                               "oracle": oracle,
                               "oracle_status": oracle.get("status", "not_checked"),
                               "oracle_checks": oracle.get("checks", []),
                               "oracle_errors": oracle.get("errors", []),
                               "actual_outcome": outcome,
                               "semantic_classification": semantic_classification,
                               "evidence_status": evidence_status,
                               "debug_evidence": debug_evidence,
                               "catalog_revision": (getattr(session_spec, "catalog_revision", None)
                                   or result.get("metrics", {}).get("catalog_revision")
                                   or result.get("catalog_revision")
                                   or next((call.get("catalog_revision") for call in
                                            (result.get("metrics", {}).get("model_call_details") or [])
                                            if call.get("stage") == "task_understanding"
                                            and call.get("catalog_revision")), None)),
                               # Never overwrite the compiler revision above
                               # with the runtime value.  Both are required to
                               # prove a run used the intended OLS snapshot.
                               "runtime_catalog_revision": self.runtime_catalog_revision,
                               "classification": classification,
                               "variant_id": session_spec.variant_id,
                               "equivalence_group": session_spec.equivalence_group,
                               "parent_variant_id": session_spec.parent_variant_id,
                               "fixture_id": session_spec.fixture_id,
                               "asset_seed": session_spec.asset_seed,
                               "seed_algorithm": getattr(session_spec, "seed_algorithm", None),
                               "parent_run_id": getattr(session_spec, "parent_run_id", None),
                               "parent_scene_path": getattr(session_spec, "parent_scene_path", None),
                               "parent_scene_digest": getattr(session_spec, "parent_scene_digest", None),
                               "baseline_digest": getattr(session_spec, "baseline_digest", None),
                               "role_bindings": getattr(session_spec, "role_bindings", {}) or {}}
                        if assertion_error:
                            row["assertion_error"] = assertion_error
                        results.append(row)
                        # Correct clarifications and safe rejections are valid
                        # matrix observations, not dependency failures.  They
                        # must not be used as parent snapshots, but a later
                        # turn in the same authored session may continue after
                        # the user supplies the missing information.
                        waiting_for_bootstrap = (
                            screenshot.get("reason") == "camera_not_bound" and not result.get("commitReceipts")
                            and camera_id is None and current.get("objects") == [] and current.get("scene_id") == 0
                            and before_identity == identity and semantic_ok and execution_ok
                            and assertion_result == "passed" and outcome == "clarification_required"
                            and oracle.get("status") == "expected_clarification"
                        )
                        if waiting_for_bootstrap:
                            evidence_blocked = self.screenshot_required
                        elif classification in {"failed_assertion", "failed_protocol/runtime", "blocked"}:
                            failed = True
                        world = current
                    except Exception as exc:
                        row_status, row_outcome, row_error = _classify_batch_error(exc)
                        failed = failed or row_status == "failed"
                        row = {"session": name, **({"case_id":item.case_id,"pair_id":item.pair_id} if item else {}), "turn": turn_index, "instruction": instruction,
                               "status": row_status, "outcome": row_outcome, "error": row_error,
                               "failure_class": row_error.get("failure_class"),
                               "classification": ("capability_unsupported" if row_error.get("failure_class") == "capability_unsupported"
                                                   else "failed_protocol/runtime"),
                               "expected_assertions": session_spec.expected_assertions}
                        (turn_root / "error.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
                        (turn_root / "task_result.json").write_text(json.dumps({"outcome": row_outcome, "executed": False,
                            "failure_class": row_error.get("failure_class"), "error": row_error}, ensure_ascii=False, indent=2), encoding="utf-8")
                        # Preserve the post-failure scene evidence whenever the browser is still
                        # reachable.  A transport failure must never silently discard the reply
                        # context or make a stale screenshot look current.
                        try:
                            current = self._world(browser_id)
                            identity = self._identity(current)
                            (turn_root / "scene.json").write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
                            (turn_root / "scene_identity.json").write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception as snapshot_exc:
                            row["scene_snapshot_error"] = str(snapshot_exc)
                        results.append(row)
            except Exception as exc:
                failed = True
                results.append({"session": name, **({"case_id":item.case_id,"pair_id":item.pair_id} if item else {}), "output_name": output_name,
                                "difficulty": session_spec.difficulty,
                                "category": session_spec.category,
                                "turn": 0, "status": "failed", "error": str(exc)})
                write_session_summary("failed", str(exc))
                session_summaries.append({"session": name, "sessionID": session_record.get("sessionID"),
                                          "status": "failed", "error": str(exc)})
                continue
            session_status = "failed" if failed else "blocked" if evidence_blocked else "passed"
            write_session_summary(session_status)
            session_summaries.append({"session": name, "sessionID": session_record.get("sessionID"),
                                      "status": session_status})
        summary = {"semantic_statistics":semantic_stats(results), "transport": "service", "browserID": browser_id, "health": health,
                   "sessions": session_summaries, "turns": results,
                   "totals": {status: sum(item.get("status") == status for item in results)
                              for status in ("passed", "failed", "blocked", "skipped")},
            "classification_counts": {
                       classification: sum(item.get("classification", "not_run") == classification for item in results)
                       for classification in (
                           "passed", "failed_assertion", "failed_protocol/runtime",
                           "expected_clarification", "expected_safe_rejection",
                           "blocked_fixture", "skipped_parent_not_satisfied", "not_run", "capability_unsupported"
                       )
                   }}
        (root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = ["# Batch test summary", "", f"Browser: `{browser_id}`", ""]
        for item in results:
            lines.append(f"- {item['session']} / turn {item['turn']}: **{item['status']}** — {item.get('instruction', '')}")
        (root / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        _write_results_workbook(root, results)
        return summary, root
