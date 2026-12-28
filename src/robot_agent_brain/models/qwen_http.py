from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from copy import deepcopy
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit, urlunsplit
from typing import Any

import httpx
from ..reliability import current as current_attempt
from ..semantic_context import VISUAL
from pydantic import ValidationError

from ..contracts.camera import CameraFrame
from ..contracts.task_intent import TaskIntent
from ..errors import BrainError
from ..perf_trace import timed, span
from .prompts import TASK_UNDERSTANDING_PROMPT, VISION_GROUNDING_PROMPT, SKILL_PLANNING_PROMPT, prompt_payload, build_asset_catalog_prompt
from .skill_planning import SkillPlanningRequest, SkillPlanLLMOutput
from .task_understanding import (TaskUnderstandingRequest, parse_qwen_turn,
                                  task_understanding_v3_wire_schema)
from .vision_grounding import VisionEntity, VisionGroundingOutput
from .failure_context import FailureContextRequest, FailureContextDecision, failure_context_wire_schema
from .literal_evidence import ClauseLiterals
from . import legacy_understanding
# Preserve import paths used by v1 diagnostics. No role decoder calls these.
from .legacy_understanding import (
    _normalize_recovery_comparative_selection as _normalize_recovery_comparative_selection,
    _repair_drawer_push_synonym as _repair_drawer_push_synonym,
    _repair_live_explicit_instance_delete as _repair_live_explicit_instance_delete,
    _repair_live_posture_clarification as _repair_live_posture_clarification,
    _repair_live_scene_edit_quantity as _repair_live_scene_edit_quantity,
)


def _capacity_code(response):
    """Classify the provider's error envelope, never a user's prompt."""
    if response.status_code not in (400, 413, 429, 500, 503, 507):
        return None
    try:
        envelope = response.json()
    except (ValueError, TypeError):
        return None
    detail = envelope.get("error") if isinstance(envelope, dict) else None
    if not isinstance(detail, dict):
        return None
    if (detail.get("code") == "context_length_exceeded" or
            detail.get("type") == "exceed_context_size_error" or
            str(detail.get("message", "")).lower().startswith(
                ("context size has been exceeded", "the request exceeds the available context size",
                 "failed to find free space in the kv cache", "kv cache is full"))):
        return "model_input_limit" if response.status_code in (400, 413) else "model_capacity"
    return None


class QwenProviderError(RuntimeError):
    def __init__(self, message, *, code="provider_error"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class QwenStageRequest:
    """Immutable wire request shared by production calls and benchmarks."""

    stage: str
    prompt: str
    content: Any
    schema: dict[str, Any]
    response_format: str
    max_completion_tokens: int | None = None
    # Diagnostic metadata only. Kept on the request so retry copies also
    # describe the actual input, independent of the provider's catalog cache.
    understanding_domain: str | None = None
    # Local evidence stays with this clause, including during a retry. Never
    # serialize this object as model content or share it across sessions.
    literals: ClauseLiterals | None = field(default=None, repr=False, compare=False)

    @property
    def system_prompt(self) -> str:
        """Explicit name used by benchmark/report consumers."""
        return self.prompt

    @property
    def user_content(self) -> Any:
        """Explicit name used by benchmark/report consumers."""
        return self.content

    def payload(self, model: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": self.prompt},
                {"role": "user", "content": self.content},
            ],
        }
        if self.max_completion_tokens is not None:
            payload["max_completion_tokens"] = self.max_completion_tokens
        if self.response_format == "json_schema":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": self.stage,
                    "strict": True,
                    "schema": self.schema,
                },
            }
        elif self.response_format == "json_object":
            payload["response_format"] = {"type": "json_object"}
        return payload


# Model-output failures the atomic planning round may quote back for one retry.
# Transport and timeout errors are deliberately absent.
ATOMIC_OUTPUT_CODES = frozenset({"skill_plan_output_invalid", "planner_unknown_skill", "model_output_not_json"})


class QwenHTTPProvider:
    """OpenAI-compatible Qwen adapter with strict Brain contracts."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout: float = 120.0,
        structured_output: bool = True,
        *,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        planner_max_completion_tokens: int = 1024,
        skill_planning_response_format: str = "json_schema",
        understanding_wire_format: str = "compact_v1",
        fusion_router_url: str | None = None,
        fusion_router_model: str = "Qwen3-1.7B",
        fusion_router_weights: Path | None = None,
        fusion_evidence_dir: Path | None = None,
        asset_catalog=None,
        live_catalog: bool | None = None,
        atomic_skill_prompt_path: str | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.structured_output = structured_output
        self.planner_max_completion_tokens = planner_max_completion_tokens
        self.skill_planning_response_format = skill_planning_response_format
        if understanding_wire_format not in {"full", "compact_v1"}:
            raise ValueError("unknown_understanding_wire_format")
        self.understanding_wire_format = understanding_wire_format
        from .fusion_router import DecisionRouter
        if fusion_router_weights is not None and not fusion_router_url:
            raise ValueError("router_weights_require_local_endpoint")
        self.fusion_router = (
            DecisionRouter(fusion_router_url, fusion_router_model, weights=fusion_router_weights)
            if fusion_router_url else None
        )
        self.fusion_evidence_dir = Path(fusion_evidence_dir) if fusion_evidence_dir else None
        self.fusion_task_id = None
        if client is not None and transport is not None:
            raise ValueError("supply either client or transport")
        self.client, self.transport = client, transport
        # A transport/client supplied by a test or replay harness is an
        # explicit compatibility boundary: it does not represent the live
        # Qwen endpoint used by the release service.  Live HTTP (the default,
        # with neither injected object) receives and must satisfy the
        # request-scoped OLS v3.1 catalog.  Callers that wrap a real endpoint
        # with a custom client can opt in explicitly with ``live_catalog``.
        self.live_catalog = (client is None and transport is None) if live_catalog is None else bool(live_catalog)
        self.calls: list[dict[str, Any]] = []
        self.turn_id: str | None = None
        self.last_raw_values: dict[str, Any] = {}
        self.last_raw_text: dict[str, str] = {}
        self.asset_catalog_prompt = ""
        self.asset_catalog_sha256 = None
        self.asset_catalog_snapshot = None
        self.atomic_skill_prompt_path = atomic_skill_prompt_path
        from .prompts import build_atomic_skill_prompt, build_dual_atomic_skill_prompt
        with span("planning.skill_prompt.load", component="brain.planning",
                  source="models/qwen_http.py:QwenHTTPProvider.__init__") as timing:
            self.atomic_skill_prompt, self.atomic_skill_source_sha256 = build_atomic_skill_prompt(
                atomic_skill_prompt_path, fusion=self.fusion_router is not None
            )
            self.dual_atomic_skill_prompt, self.dual_atomic_skill_source_sha256 = build_dual_atomic_skill_prompt(
                atomic_skill_prompt_path)
            if timing is not None:
                timing.annotate(skill_prompt_source="control_skill_md" if self.atomic_skill_source_sha256 else "bundled_fallback",
                                skill_md_sha256=self.atomic_skill_source_sha256,
                                skill_prompt_chars=len(self.atomic_skill_prompt),
                                skill_prompt_bytes=len(self.atomic_skill_prompt.encode("utf-8")))
        if asset_catalog is not None:
            self.set_asset_catalog(asset_catalog)

    def set_asset_catalog(self, assets, aliases=None, registered_profiles=None) -> None:
        from .prompts import _snapshot_for_assets
        self.asset_catalog_snapshot = _snapshot_for_assets(
            assets, aliases=aliases, registered_profiles=registered_profiles)
        self.asset_catalog_prompt, self.asset_catalog_sha256 = build_asset_catalog_prompt(
            self.asset_catalog_snapshot, aliases=aliases, snapshot=self.asset_catalog_snapshot,
            registered_profiles=registered_profiles, compact=self.understanding_wire_format == "compact_v1")

    @contextmanager
    def web_task(self, identifier):
        """Bound transient model data to one serialized Web worker request.

        Recovery and decomposition run before the first child begin_turn.
        They must not inherit the last session's turn ID, output or page.
        Detailed requests have their own on-disk evidence, even on exceptions.
        """
        self.fusion_task_id = identifier
        self.calls = []
        self.last_decomposition_pages = []
        self.begin_turn(f"web-{identifier}")
        try:
            yield
        finally:
            self.calls = []
            self.last_decomposition_pages = []
            self.last_raw_values.clear()
            self.last_raw_text.clear()
            self.turn_id = self.fusion_task_id = None
            if self.fusion_router is not None:
                self.fusion_router.calls = []
                self.fusion_router.payload = self.fusion_router.raw = None

    def begin_turn(self, request_id: str) -> None:
        """Scope the raw model evidence to one turn.

        ``_call`` only replaces the stage it actually runs, so a provider
        shared by every session would otherwise carry an earlier turn's answer
        into this turn's ``debug/raw_model_response.txt``.  ``turn_id`` makes a
        stale dump falsifiable instead of merely unlikely.
        """
        self.turn_id = request_id
        self.last_raw_values.clear()
        self.last_raw_text.clear()

    def _redact(self, text):
        return text.replace(self.api_key, "[REDACTED]") if self.api_key else text

    def _record_evidence(self, record, payload, raw):
        """Local, opt-in audit. Never persist HTTP headers or duplicate camera frames."""
        if not self.fusion_evidence_dir:
            return
        location = self.fusion_evidence_dir / record["stage"] / (record["request_id"] + ".json")
        try:
            from ..web.gateway import durable_json
            data = {"task_id": self.fusion_task_id, "turn": self.turn_id, "call": record,
                    "request": payload, "response": raw}
            if record["stage"] == "task_understanding":
                data["expanded"] = self.last_raw_values.get("task_understanding_canonical")
            value = self._redact(json.dumps(data, ensure_ascii=False))
            value = re.sub(r"data:image/[^;]+;base64,[A-Za-z0-9+/=]+", "[frame saved separately]", value)
            durable_json(location, json.loads(value))
        except (OSError, ValueError, TypeError) as exc:
            # A logging failure cannot invalidate a completed model call.
            record["evidence_error"] = type(exc).__name__

    def probe_direct(self, text):
        router = self.fusion_router
        try:
            return router.probe(text)
        finally:
            self.calls.extend(router.calls)
            for item in router.calls:
                self._record_evidence(item, router.payload, router.raw)

    def decide_routes(self, clauses):
        """A failed JEV can delegate classification, never action authorization."""
        from .fusion_router import DecisionRouter, UNAVAILABLE
        router = self.fusion_router
        attempt = current_attempt()
        if not attempt:
            return self._request_routes(router, clauses)
        calls = []
        if attempt.route_down:
            attempt.retry("jev", "probe_unavailable")
        try:
            while True:
                try:
                    return self._request_routes(router, clauses)
                except QwenProviderError as exc:
                    if exc.code not in UNAVAILABLE:
                        raise
                    if attempt.retry("jev", exc.code):
                        continue
                    if not attempt.settings.router_fallback:
                        raise
                    break
                finally:
                    calls.extend(router.calls)
            # The local chat endpoint receives just the ordered clauses and
            # the existing four-way routing grammar. Never use a fast Task
            # prediction, arbitrary remote URL or unverified partial answer.
            try:
                backup = DecisionRouter(self.base_url, self.model, client=self.client,
                                        timeout=self.timeout)
            except ValueError as exc:
                raise QwenProviderError("router_unavailable", code="router_unavailable") from exc
            backup.backup = True
            if self.api_key:
                backup.headers = {"Authorization": f"Bearer {self.api_key}"}
            backup.robot_layouts = getattr(router, "robot_layouts", False)
            if self.transport:
                backup.client = httpx.Client(transport=self.transport, trust_env=False)
            attempt.events.append({"component": "jev", "action": "fallback", "model": self.model})
            try:
                return self._request_routes(backup, clauses)
            finally:
                calls.extend(backup.calls)
                if self.transport and backup.client:
                    backup.client.close()
        finally:
            router.calls = calls

    def _request_routes(self, router, clauses):
        from .fusion_router import RouteError
        from .task_decomposition import DecompositionClarification
        try:
            return router.decide(clauses)
        except RouteError as exc:
            if router.calls:
                router.calls[-1]["guard_status"] = (
                    "blocked" if router.calls[-1].get("status") == "succeeded" else "no_decision")
                router.calls[-1]["route_error"] = str(exc)
            if str(exc) in {"router_ambiguous", "router_read_conflict", "router_motion_conflict"}:
                from ..response_language import language
                raise DecompositionClarification(
                    "Which action should I take?" if language() == "en-US"
                    else "请明确要执行的动作，或补充要查询的内容。") from exc
            raise QwenProviderError(str(exc), code=str(exc)) from exc
        finally:
            self.calls.extend(router.calls)
            for item in router.calls:
                self._record_evidence(item, router.payload, router.raw)

    def build_understanding_request(self, request: TaskUnderstandingRequest) -> QwenStageRequest:
        """Build the canonical task-understanding wire request."""
        wire = self._understanding_request(request)
        if not request.role_names:
            return wire
        if (self.fusion_router is None or not request.preserve_omissions
                or request.step_references is None or request.step_units
                or request.role_names.keys() & request.step_references.keys()):
            raise ValueError("context_role_scope_conflict")
        payload = json.loads(wire.content)
        payload["role_names"] = request.role_names
        return replace(wire, content=prompt_payload(payload), prompt=wire.prompt +
            "\nrole_names 是本步骤已明确的角色名称，用于填入指令中未指明或已被更正的对象。保留动作与未修改的条件。")

    def _understanding_request(self, request: TaskUnderstandingRequest) -> QwenStageRequest:
        from .understanding_wire import compact_prompt, compact_schema
        compact = self.understanding_wire_format == "compact_v1"
        fusion = self.fusion_router is not None
        if request.step_references is not None:
            from ..context_v3.binding import public_input
            request = public_input(request)
        literals = ClauseLiterals(request.instruction, complement=(
            compact and request.route_hint in {"scene_edit","scene_query"}
            and bool(request.scene_context.get("except_focus")))) if fusion else None
        if fusion:
            from .fusion_domains import domain_prompt, robot_request, specialize
            if not request.route_hint:
                raise ValueError("fusion_route_required")
            if request.route_hint == "robot_task":
                prompt, payload, schema = robot_request(request, compact, literals=literals)
                if request._v4 is not None:
                    from ..v4.truth import project
                    prompt, payload, schema = project(prompt, payload, schema, request._v4, visual=VISUAL.get() is not None or bool(getattr(getattr(self,"light",None),"heads",{}).get(False)))
                return QwenStageRequest(stage="task_understanding", prompt=prompt,
                    content=prompt_payload(payload), schema=schema, response_format="json_schema",
                    understanding_domain="robot_task", literals=literals)
            if compact and request.route_hint == "scene_edit":
                from .edit_roles import project_references
                request = project_references(request)
        if request.asset_catalog is not None and (
                self.asset_catalog_snapshot is None or
                request.asset_catalog.revision != self.asset_catalog_snapshot.revision):
            self.set_asset_catalog(request.asset_catalog)
        from ..semantics.layout_selection import selection_evidence
        typed_layout = fusion and compact and request.route_hint == "scene_layout"
        group_allowed = False
        member_counts = None
        evidence = (selection_evidence(request.instruction, request.asset_catalog)
                    if not fusion or request.route_hint == "scene_layout" and not compact else None)
        make_schema = compact_schema if compact else task_understanding_v3_wire_schema
        schema = make_schema(layout_evidence=evidence)
        payload = self._understanding_payload(request)
        if request.asset_catalog is not None:
            from .request_schema import constrain_landing_basis, reference_schema
            schema = reference_schema(schema, request.instruction, compact=compact,
                                      grant=literals.references if fusion else None,
                                      focus=request.scene_context.get("focus"), markers=request.scene_context.get("focus_markers"))
            if not (fusion and compact):
                constrain_landing_basis(schema, request.instruction, compact=compact)
            if compact and (not fusion or request.route_hint == "scene_edit"):
                from .request_schema import constrain_qualitative_scale
                constrain_qualitative_scale(schema, request.instruction)
        if typed_layout:
            from .layout_roles import specialize_layout
            markers = request.scene_context.get("focus_markers") or {}
            counts = request.scene_context.get("focused_member_counts")
            group_allowed = bool(counts and markers.get("dialogue_ref_set")
                                 and set(counts) == set(markers["dialogue_ref_set"]))
            if "members" in (request.step_references or {}):
                member_counts = (request.step_members or {}).get("members", {})
            from .fusion_roles import has_group_reference
            union = (request.step_references is not None and not member_counts
                     and has_group_reference(request.instruction))
            groups = specialize_layout(schema["$defs"], whole_group=group_allowed,
                                       context=request.scene_context, evidence=literals,
                                       member_counts=member_counts, allow_unions=union)
            if groups:
                payload["inventory"] = groups
        elif request.asset_catalog is not None and (not fusion or request.route_hint == "scene_layout"):
            from .request_schema import legacy_layout_schema
            legacy_layout_schema(schema, request, payload, evidence, compact=compact)
        if fusion:
            schema, keys = specialize(schema, request.route_hint, compact)
            if compact and request.route_hint == "scene_layout":
                from .layout_roles import VERSION as layout_version
                for branch in schema["anyOf"]:
                    branch["properties"]["v"] = {"type":"string", "const":layout_version}
                keys.add("layout_members")
                if group_allowed and "previous:all" not in groups:
                    keys.add("previous_group")
                if "previous:all" in groups:
                    keys.add("current_inventory")
            # The workspace has an internal role called primary_table.
            # Only the environment selector is meaningful on the wire.
            # Reads have no implicit support scope at all.
            workspace = payload.get("workspace", {})
            if request.route_hint == "scene_query":
                payload["workspace"] = {key: workspace[key] for key in
                                        ("mode", "coordinate_convention", "default_plane") if key in workspace}
            elif workspace.get("default_support") == "primary_table":
                from ..semantics.scene_references import SceneReferenceCatalog
                payload["workspace"] = dict(workspace, default_support=SceneReferenceCatalog().canonical("table"))
            # The legacy pipeline carries a trusted reference annotation in a
            # suffix. It helps select instances but can never be part of the
            # user's quoted clause (e.g. a measured length). Only expose it
            # separately, also when the same stage is retried.
            from .fusion_domains import scene_payload
            payload["scene_context"] = scene_payload(payload["scene_context"], request.instruction,
                                                     grant=literals.references)
            if "current_inventory" in keys:
                selected = {oid for row in request.scene_context["focus"].values()
                            if row.get("current") for oid in row["ids"]}
                payload["scene_context"]["objects"] = [
                    {**obj, "in_previous_selection": True} if obj["object_id"] in selected else obj
                    for obj in payload["scene_context"]["objects"]]
            if "previous_group" in keys or "current_inventory" in keys:
                for field in ("focus", "focus_markers", "focused_member_counts"):
                    if "previous_group" in keys and field == "focused_member_counts":
                        continue
                    payload["scene_context"].pop(field, None)
            annotation = re.search(r" (\[dialogue_(?:ref_set|ref|exclude)=[^\]]+\])\Z",
                                   request.instruction)
            if annotation:
                payload["instruction"] = request.instruction[:annotation.start()]
                if "previous_group" not in keys:
                    payload["scene_context"]["dialogue_annotation"] = annotation[1]
            if request.route_hint in {"scene_edit", "scene_query"}:
                from .fusion_domains import constrain_entity_scope
                options = constrain_entity_scope(schema, request, compact)
                dictionary = request.scene_context.get("reference_names", request.scene_context.get("query_names"))
                groups = (dictionary or {}).get("groups")
                if options:
                    additional = options if request.route_hint == "scene_edit" else {
                        k:v for k,v in options.items() if not groups or k not in groups}
                    if additional:
                        payload["mentioned_names"] = additional
                if groups:
                    payload["name_sets"] = groups
            if compact and request.route_hint == "scene_edit":
                from .fusion_domains import restrict_creation_colors
                restrict_creation_colors(schema, literals)
            if request.route_hint == "scene_edit":
                from .fusion_domains import constrain_measurements, constrain_placement_evidence
                constrain_placement_evidence(schema, literals, compact)
                constrain_measurements(schema, literals, compact)
            from .fusion_domains import constrain_focus_identity
            constrain_focus_identity(schema, request.scene_context, compact)
            if request.route_hint == "scene_query":
                from .fusion_domains import constrain_query_fields
                constrain_query_fields(schema, compact, payload["instruction"])
            if compact and request.route_hint != "scene_layout":
                from .fusion_roles import project_grammar
                names = {name for matches in options.values() for name in matches}
                project_grammar(schema, keys, request.route_hint, literals, names,
                    catalog=request.asset_catalog,
                    step_references=request.step_references,
                    reference_context=request.scene_context if dictionary is not None else None)
                if request.step_references is not None and request.route_hint == "scene_edit":
                    from .edit_roles import restrict_existing_counts
                    restrict_existing_counts(schema["$defs"], literals, request.step_members)
            if compact and request.route_hint == "scene_edit":
                from .edit_roles import project_history
                if project_history(schema["$defs"], payload["scene_context"]):
                    keys.add("whole_focus")
            prompt = domain_prompt(request.route_hint, compact, keys, unified=request.step_references is not None)
            if request.step_references is not None:
                payload["step_references"] = request.step_references
                if compact and request.route_hint in {"scene_edit", "scene_query"}:
                    if "exclude" in request.step_references:
                        prompt += ("\n上游已按实例排除前文成员。剩余集合直接用 remaining，"
                                   "不要根据上轮位置或颜色再排除一次。by 只表达本轮额外指定的条件。"
                                   if "remaining" in keys else
                                   "\n引用的排除项已按实例绑定，不要用其位置或属性重复筛除。")
                    elif (request.route_hint == "scene_query" and not request.step_references
                          and len(options) == 1 and request.instruction.count(next(iter(options))) == 1):
                        prompt += ("\n本轮只出现一个已知名词。若询问它的位置，sq 只填 qt=position 和 t。"
                                   "rf 代表用户另外点名的比较对象，绝不能用 object 作为缺省的参照物。")
                    elif (request.route_hint == "scene_edit" and not request.step_references
                          and literals.placement[0] and len(options) == 1
                          and request.instruction.count(next(iter(options))) == 1):
                        from .edit_roles import separate_unary_directions
                        separate_unary_directions(schema["$defs"])
                        prompt += ("\n只有一个名词角色。选同类候选中的一侧时只写一元筛选，"
                                   "两者比较用最值，不要把这个名词再填为自身的参照物。")
                if typed_layout and union and len(groups) > 1:
                    prompt += ("\n重排多个种类的全部实例时，it 直接写由多个互不重叠的 inventory 键组成的数组，"
                               "顺序按原句。按属性或具体数量筛选再用 via=existing。")
                if request.step_references:
                    payload["step_members"] = request.step_members or {}
                    group = ("bound_set 为可供选择的一组，按本轮要求筛选，ct 是筛选后实际操作的数量"
                             if request.preserve_omissions else "bound_set 为指定整组")
                    prompt += ("\nstep_references 是该步骤已授权的角色，step_members 给出对应的名称与数量。"
                               f"bound 是已有实例，{group}，exclude 是要排除的实例。"
                               "按角色填写相应的实体和数量，由本地绑定实例，不猜测对象编号。")
                    if request.route_hint == "scene_edit" and "bound_set" in request.step_references.values():
                        prompt += ("\n集合本身已由上游限定，操作组内全部同类成员时用 by=any、ct=all。"
                                   "只有本步要求按成员原位置进一步筛选时才加空间条件，移动方向不算筛选条件。")
                    if member_counts:
                        prompt += ("\n本步重排已指定的成员，op 用 rearrange，it.via 用 existing。"
                                   "在 it.as 中按 step_members.members 每种名称填写一次 ay 和对应的 ct。")
            from ..semantics.spatial_phrases import requests_original_scene
            original = request.scene_context.get("original_snapshot")
            if requests_original_scene(request.instruction) and isinstance(original, dict):
                payload["scene_context"]["original_snapshot"] = scene_payload(original, request.instruction,
                                                                              grant=literals.references)
            if request.route_hint != "scene_layout" or typed_layout:
                for name in ("layout_order_only", "layout_order_hint", "layout_member_evidence", "layout_operation_hint"):
                    payload.pop(name, None)
        else:
            prompt = compact_prompt(TASK_UNDERSTANDING_PROMPT) if compact else TASK_UNDERSTANDING_PROMPT
        if (request.scene_context.get("focused_member_counts") and
                (not fusion or request.route_hint == "scene_edit" and "whole_focus" not in keys)):
            payload["group_binding"] = {"members_by_semantic_name": request.scene_context["focused_member_counts"],
                "rule": "对整组共同编辑时，每种语义名分别建立实体，并各自引用对应的完整焦点子集。同一位移适用于每个目标，不要将多个资产名拼接成一个名称。"}
        if fusion and compact and "base" in keys and "except_focus" in request.scene_context:
            # A non-mutating description of both domains. Never derive which entity
            # (if any) uses the complement by scanning the UI instruction.
            previous = payload["scene_context"].pop("except_focus")["excluded_counts"]
            payload["candidate_scopes"] = {
                "previous_selection": previous,
                ("remaining" if "remaining" in keys else "except_focus"):
                    "其余成员、其他对象、另一个 / remaining, the other(s) = 排除上轮已选成员",
                ("including_previous" if "remaining" in keys else "scene"):
                    "所有成员、全部、未排除上轮成员 / all, including previous",
            }
        if not fusion or request.route_hint != "scene_query":
            prompt += self.asset_catalog_prompt
        if not fusion and request.scene_context.get("task_recipes"):
            from .prompts import cooperative_understanding_rules
            from .request_schema import cooperative_operation_schema
            schema = cooperative_operation_schema(schema, compact=compact)
            prompt += cooperative_understanding_rules(compact)
        if not fusion and request.asset_catalog is not None:
            from .request_schema import require_robot_targets
            require_robot_targets(schema, compact=compact, instruction=request.instruction)
        # A query expresses a selector, never a list of results. Bound the
        # generation separately from D and from multi-operation plans.
        query_limit = None
        if fusion and request.route_hint == "scene_query":
            query_limit = min(self.planner_max_completion_tokens,
                              max(1024 if compact else 2048, 12 * len(request.instruction)))
        return QwenStageRequest(
            stage="task_understanding", prompt=prompt,
            content=prompt_payload(payload),
            understanding_domain=request.route_hint if fusion else None, literals=literals,
            max_completion_tokens=query_limit,
            schema=schema,
            response_format="json_schema" if self.structured_output else "text",
        )

    def build_vision_request(self, frame: CameraFrame,
                             entities: list[VisionEntity]) -> QwenStageRequest:
        """Build the canonical image-plus-entity grounding request."""
        if frame.rgb is None:
            raise QwenProviderError("vision_grounding: RGB frame is missing")
        content = [
            {"type": "text", "text": prompt_payload({
                "entities": [item.model_dump(mode="json") for item in entities]
            })},
            {"type": "image_url", "image_url": {
                "url": f"data:image/png;base64,{base64.b64encode(frame.rgb).decode('ascii')}"
            }},
        ]
        return QwenStageRequest(
            stage="vision_grounding",
            prompt=VISION_GROUNDING_PROMPT,
            content=content,
            schema=VisionGroundingOutput.model_json_schema(),
            response_format="json_schema" if self.structured_output else "text",
        )

    @timed("planning.context_pack", component="brain.models")
    def build_atomic_planning_request(self, context) -> QwenStageRequest:
        """Build the control atomic-skill request used by the live planner."""
        from ..contracts.commands_atomic import AtomicCommandDraft
        budget = min(self.planner_max_completion_tokens,
                     256 + 512 * max(len(context.operations), 1))
        prompt = self.atomic_skill_prompt
        if len(context.operations) > 1:
            prompt += ("\n本请求是一个连续机器人操作段：按 operations 顺序生成一份完整 commands，"
                       "所有操作共用控制端的运行时状态。保留跨操作持物关系，不在子任务边界"
                       "额外初始化或回 home；用户明确要求或技能规范确有要求的动作仍须保留。"
                       "command_id 在整份文档中唯一，不省略任何操作。")
        return QwenStageRequest(
            stage="skill_planning",
            prompt=prompt,
            content=prompt_payload(context.model_dump(mode="json", exclude_none=True)),
            schema=(AtomicCommandDraft.single_arm_schema()
                    if self.fusion_router is not None and self.skill_planning_response_format == "json_schema"
                    else AtomicCommandDraft.model_json_schema()),
            response_format=(self.skill_planning_response_format
                             if self.structured_output else "text"),
            max_completion_tokens=budget,
        )

    def _call(self, stage: str, prompt: str, content, schema: dict[str, Any], parse=None, *,
              max_completion_tokens=None, response_format: str | None = None,
              retry_index=0, retry_reason=None):
        request = QwenStageRequest(
            stage=stage,
            prompt=prompt,
            content=content,
            schema=schema,
            response_format=response_format or ("json_schema" if self.structured_output else "text"),
            max_completion_tokens=max_completion_tokens,
        )
        return self._call_request(request, parse, retry_index=retry_index, retry_reason=retry_reason)

    def _call_request(self, request: QwenStageRequest, parse=None, *, retry_index=0, retry_reason=None):
        """Bound transient inference errors here, below every side effect.

        Semantic repairs, paginated C+D and explicit correction requests have
        their own validation. Do not wrap them in another retry loop.
        """
        from ..semantic_context import ACTIVE
        if ACTIVE.get() is not None and request.stage == "task_understanding":
            from ..semantic_planning.evidence import edit_request
            request, parse = edit_request(request, parse)
        attempt = current_attempt()
        if not attempt:
            return self._call_once(request, parse, retry_index=retry_index, retry_reason=retry_reason)
        stage = request.stage
        limit = min(self.timeout, attempt.model_limit(stage))
        while True:
            phase = "vision" if any(x in stage for x in ("vision", "observation", "placement")) else "model"
            attempt.advance("retry" if retry_index else phase, timeout=limit + 1)
            try:
                return self._call_once(request, parse, retry_index=retry_index,
                                       retry_reason=retry_reason, timeout=limit)
            except QwenProviderError as exc:
                cause = exc.__cause__
                if exc.code == "model_capacity":
                    reason = exc.code
                elif isinstance(cause, httpx.TimeoutException):
                    reason = "model_timeout"
                elif isinstance(cause, httpx.TransportError):
                    reason = "model_unavailable"
                elif isinstance(cause, httpx.HTTPStatusError) and (
                        cause.response.status_code in {408, 429} or cause.response.status_code >= 500):
                    reason = "model_unavailable"
                elif exc.code == "model_output_not_json" and (
                    stage not in {"context_decomposition", "task_decomposition", "skill_planning"}
                    # V4.11's single C+D reader has no internal JSON retry loop.
                    # Legacy paginated readers keep their original repair budget.
                    or (stage == "context_decomposition" and ACTIVE.get() is not None)
                ):
                    reason = exc.code
                elif exc.code == "model_envelope_invalid":
                    reason = exc.code
                else:
                    raise
                if stage == "vision_identity" or retry_index or not attempt.retry("qwen:" + stage, reason):
                    raise QwenProviderError(reason, code=reason) from exc
                if reason == "model_capacity":
                    # The local backend can reject a whole concurrent batch.
                    # Stagger the only retry in the worker, never in the HTTP loop.
                    time.sleep(min(limit / 4, .35 + .19 * (attempt.identifier % 5)))
                retry_index, retry_reason = 1, reason
            finally:
                attempt.advance("planning")

    @timed("qwen.call", component="brain.models")
    def _call_once(self, request: QwenStageRequest, parse=None, *, retry_index=0, retry_reason=None,
                   timeout=None):
        """Execute one already-built request and retain historical diagnostics."""
        from ..response_language import language
        if request.stage in {"task_understanding", "composite_understanding", "task_decomposition",
                              "context_decomposition", "failure_context"}:
            request = replace(request, prompt=request.prompt +
                "\nWrite user-facing questions in " + language() + ". Keep protocol keys and enum values unchanged.")
        stage = request.stage
        prompt = request.prompt
        schema = request.schema
        format_kind = request.response_format
        with span("planning.prompt_pack", component="brain.models", source="models/qwen_http.py:QwenStageRequest.payload", stage=stage):
            payload = request.payload(self.model)
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        request_id = uuid.uuid4().hex
        headers["X-Request-ID"] = request_id
        url = urlsplit(self.base_url)
        summary_url = urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, "", ""))
        record = {"stage":stage, "status":"failed", "request_id":request_id,
                  "model":self.model, "base_url":summary_url, "finish_reason":None, "usage":None}
        # Keep the real model-input identity in evidence without persisting the
        # full prompt or JSON schema.  This lets a C7 run prove which prompt
        # and contract were used while keeping local asset names/paths out of
        # the diagnostic record.
        record["prompt_bytes"] = len(prompt.encode("utf-8"))
        record["user_content_bytes"] = len(json.dumps(request.content, ensure_ascii=False).encode("utf-8")) if not isinstance(request.content, str) else len(request.content.encode("utf-8"))
        record["prompt_sha256"] = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        record["schema_sha256"] = hashlib.sha256(
            json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        # ``schema_sha256`` identifies the contract the answer was parsed against;
        # ``response_format`` records whether that contract was also sent to the
        # endpoint.  The atomic planning round validates locally without pinning
        # a server-side grammar.
        record["response_format"] = format_kind
        if retry_index:
            record.update(retry_index=retry_index, retry_reason=retry_reason)
        if stage == "task_understanding":
            record["wire_format"] = self.understanding_wire_format
            if request.understanding_domain:
                record["understanding_domain"] = request.understanding_domain
                if self.understanding_wire_format == "compact_v1":
                    record["wire_protocol"] = request.schema["anyOf"][0]["properties"]["v"]["const"]
        if (stage == "task_understanding" and self.asset_catalog_sha256
                and request.understanding_domain not in ("robot_task", "scene_query")):
            record["asset_catalog_sha256"] = self.asset_catalog_sha256
            if self.asset_catalog_snapshot is not None:
                record["catalog_revision"] = self.asset_catalog_snapshot.revision
        if stage == "skill_planning" and self.atomic_skill_source_sha256:
            record["skill_md_sha256"] = self.atomic_skill_source_sha256
            record["skill_md_path"] = self.atomic_skill_prompt_path
        started = time.monotonic()
        self.last_raw_text.pop(stage, None)
        self.last_raw_values.pop(stage, None)
        if stage == "task_understanding":
            # A failed retry must not retain the previous response's expansion.
            self.last_raw_text.pop("task_understanding_canonical", None)
            self.last_raw_values.pop("task_understanding_canonical", None)
        response = None
        http_timing = None
        try:
            with span("qwen.http_wait", component="qwen", source="models/qwen_http.py:QwenHTTPProvider._call_request",
                      stage=stage, http_request_id=request_id, requests=1, wait_kind="http",
                      prompt_chars=len(prompt), response_format=format_kind,
                      retry_index=retry_index, retry_reason=retry_reason,
                      prompt_tokens=None, completion_tokens=None, total_tokens=None) as http_timing:
                if http_timing is not None:
                    http_timing.annotate(request_body_bytes=len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
                                         prompt_bytes=len(prompt.encode("utf-8")))
                if self.client is not None:
                    response = self.client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload, timeout=timeout or self.timeout)
                else:
                    with httpx.Client(transport=self.transport) as client:
                        response = client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload, timeout=timeout or self.timeout)
            record["http_status"] = response.status_code
            record["response_request_id"] = response.headers.get("x-request-id")
            self.last_raw_text[stage] = self._redact(response.text)
            response.raise_for_status()
            try:
                body = response.json()
                if not isinstance(body, dict):
                    raise TypeError("invalid_response")
            except (ValueError, TypeError) as exc:
                raise QwenProviderError("invalid_model_envelope",
                                        code="model_envelope_invalid" if current_attempt() else "provider_error") from exc
            usage = body.get("usage")
            # Only timings returned on this HTTP response are attributable.
            record["completion_id"] = body.get("id")
            if isinstance(body.get("timings"), dict):
                record["server_timings"] = {k: v for k, v in body["timings"].items()
                                             if isinstance(v, (int, float)) and not isinstance(v, bool)}
            if isinstance(usage, dict):
                record["usage"] = {k:v for k,v in usage.items() if k in {"prompt_tokens", "completion_tokens", "total_tokens"} and isinstance(v, int)}
                record.update(record["usage"])
            try:
                choice = body["choices"][0]
                raw = choice["message"]["content"]
                if not isinstance(raw, str):
                    raise TypeError("missing_content")
            except (KeyError, IndexError, TypeError) as exc:
                raise QwenProviderError("invalid_model_envelope",
                                        code="model_envelope_invalid" if current_attempt() else "provider_error") from exc
            record["finish_reason"] = choice.get("finish_reason")
            self.last_raw_text[stage] = self._redact(raw)
            if record["finish_reason"] == "length":
                if record.get("understanding_domain") == "scene_query":
                    raise QwenProviderError("model_output_truncated", code="model_output_truncated")
                raise QwenProviderError("model_output_truncated")
            with span("qwen.json_parse", component="brain.models", source="models/qwen_http.py:_extract_json", stage=stage):
                value = _extract_json(raw)
            self.last_raw_values[stage] = deepcopy(value)
            with span("qwen.semantic_validate", component="brain.models", source="models/qwen_http.py:QwenHTTPProvider._call_request", stage=stage):
                result = parse(value) if parse else value
            record["status"] = "succeeded"
            return result
        except BrainError as exc:
            # The model response reached the endpoint and parsed as JSON, but
            # the Brain rejected its semantic contract. Preserve the precise
            # stage/code instead of wrapping it as a provider transport error.
            # A provider call itself completed with an unusable model output;
            # keep the call record in the historical ``failed`` bucket while
            # exposing the precise semantic code separately.
            record["status"] = "failed"
            record["error"] = self._redact(f"{type(exc).__name__}: {exc}")
            record["error_code"] = exc.issue.code
            # Keep the provider boundary exception stable for callers while
            # preserving the semantic/protocol code for AgentApplication and
            # the task result.  Transport failures remain provider_error;
            # model JSON that parses but violates a contract is not silently
            # relabeled as a network/provider failure.
            raise QwenProviderError(f"{stage}: {record['error']}", code=exc.issue.code) from exc
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, QwenProviderError) as exc:
            record["error"] = self._redact(f"{type(exc).__name__}: {exc}")
            text = str(exc)
            semantic_prefixes = (
                "task_semantic_invalid", "scene_edit_", "scene_replace_", "query_",
                "dialogue_", "motion_distance_evidence_missing", "motion_clause_binding_ambiguous",
            )
            # A VLM response can be valid JSON but still violate the strict
            # detection contract (for example, a reversed bbox).  This is a
            # model-output schema problem, not transport failure, and must be
            # distinguishable in the task report/UI.
            if isinstance(exc, QwenProviderError) and exc.code != "provider_error":
                code = exc.code
            elif current_attempt() and isinstance(exc, httpx.HTTPStatusError):
                code = _capacity_code(exc.response) or "provider_error"
            elif stage == "vision_grounding" and isinstance(exc, ValidationError):
                code = "vision_output_schema_invalid"
            else:
                code = "semantic_protocol_error" if text.startswith(semantic_prefixes) else "provider_error"
            if text in {"motion_distance_evidence_missing", "motion_clause_binding_ambiguous",
                        "placement_offset_evidence_missing", "placement_offset_basis_mismatch",
                        "placement_offset_reference_conflict", "measurement_binding_mismatch"}:
                code = text
            if code == "semantic_protocol_error":
                record["status"] = "rejected"
            if stage == "layout_planning" and isinstance(exc, ValidationError):
                code = "provider_output_schema_invalid"
            if stage == "skill_planning" and isinstance(exc, ValidationError):
                invalid_skill = any(e["loc"][-1:] in (("skill",), ("skill_name",)) and e["type"] == "enum"
                                    for e in exc.errors())
                code = "planner_unknown_skill" if invalid_skill else "skill_plan_output_invalid"
            record["error_code"] = code
            raise QwenProviderError(f"{stage}: {record['error']}", code=code) from exc
        finally:
            record["elapsed_seconds"] = time.monotonic() - started
            self.calls.append(record)
            self._record_evidence(record, payload, self.last_raw_text.get(stage))
            # Reuse the provider's existing usage record; never estimate tokens
            # from characters or put raw responses/exception text in PerfTrace.
            if http_timing is not None:
                if response is not None:
                    http_timing.annotate(response_chars=len(response.text))
                http_timing.annotate(**{key: record[key] for key in (
                    "prompt_tokens", "completion_tokens", "total_tokens", "finish_reason",
                    "http_status", "skill_md_sha256", "status") if key in record})

    def understand(self, request: TaskUnderstandingRequest) -> TaskIntent:
        """Legacy TaskIntent adapter backed by the same v3 wire contract.

        ``understand_turn`` is the canonical route-aware API.  This method is
        retained for providers implementing the older TaskUnderstandingProvider
        protocol, but it must not reintroduce the historical v2 prompt/schema
        pair.  Non-robot routes are deliberately rejected because this method
        cannot represent their payloads as TaskIntent.
        """
        turn = self.understand_turn(request)
        if turn.task_intent is None:
            raise QwenProviderError("task_semantic_invalid: task understanding did not return robot_task",
                                    code="semantic_protocol_error")
        return turn.task_intent

    @timed("qwen.task_understanding", component="brain.models")
    def understand_composite(self, request: TaskUnderstandingRequest):
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import ValidationError as SchemaValidationError
        from .composite_understanding import composite_wire_schema, COMPOSITE_ENVELOPE_RULES
        from ..contracts.composite_turn import CompositeTask
        if request.asset_catalog is None and self.asset_catalog_snapshot is not None:
            request = request.model_copy(update={"asset_catalog": self.asset_catalog_snapshot})
        base = self.build_understanding_request(request)
        schema = composite_wire_schema(base.schema)

        def parse(value):
            try:
                Draft202012Validator(schema).validate(value)
            except SchemaValidationError as exc:
                path = ".".join(str(part) for part in exc.absolute_path) or "$"
                raise QwenProviderError(f"composite_understanding: {path}: {exc.message}",
                                        code="provider_output_schema_invalid") from exc
            phases, canonical = [], []
            for phase in value["phases"]:
                payload = phase["payload"]
                if self.understanding_wire_format == "compact_v1":
                    from .understanding_wire import decode
                    payload = decode(payload)
                from .request_schema import validate_reference_authority
                payload = validate_reference_authority(payload, phase["instruction"],
                    focus=request.scene_context.get("focus"), markers=request.scene_context.get("focus_markers"))
                turn = parse_qwen_turn(payload, phase["instruction"])
                from ..semantics.layout_membership import ordering_evidence, preserve_ordering
                axis, order_only = ordering_evidence(phase["instruction"])
                turn = preserve_ordering(turn, request.model_copy(update={"layout_order_hint": axis,
                                                                          "layout_order_only": order_only}))
                from ..semantics.attribute_evidence import preserve_edit_colors
                turn, color_evidence = preserve_edit_colors(turn, request.model_copy(
                    update={"instruction": phase["instruction"]}))
                if color_evidence:
                    self.last_raw_text["composite_color_evidence"] = json.dumps(color_evidence, ensure_ascii=False)
                if request.asset_catalog is not None:
                    self._validate_live_asset_choices(payload, request.model_copy(
                        update={"instruction": phase["instruction"]}))
                phases.append(turn.model_copy(update={"asset_catalog_revision":
                    request.asset_catalog.revision if request.asset_catalog is not None else None}))
                canonical.append(payload)
            result = CompositeTask(instruction=request.instruction, phases=phases)
            self.last_raw_values["composite_understanding_canonical"] = deepcopy(canonical)
            self.last_raw_text["composite_understanding_canonical"] = json.dumps(canonical, ensure_ascii=False)
            return result

        return self._call_request(replace(base, stage="composite_understanding",
            prompt=base.prompt + COMPOSITE_ENVELOPE_RULES, schema=schema), parse)

    def understand_turn(self, request: TaskUnderstandingRequest):
        fusion = self.fusion_router is not None
        robot = fusion and request.route_hint == "robot_task"
        subject_kind = request._bound_subject_kind if robot else None
        if robot:
            facts = request._v4
            request = TaskUnderstandingRequest(instruction=request.instruction,
                route_hint="robot_task", task_memory=request.task_memory,
                step_references=request.step_references, step_units=request.step_units,
                role_names=request.role_names, preserve_omissions=request.preserve_omissions)
            request._v4 = facts
        if not robot and request.asset_catalog is None and self.asset_catalog_snapshot is not None:
            # Direct callers use the same immutable snapshot for prompt,
            # revision and validation, just like BrainPipeline callers.
            request = request.model_copy(update={"asset_catalog": self.asset_catalog_snapshot})
        if request.asset_catalog is not None and (
                self.asset_catalog_snapshot is None
                or request.asset_catalog.revision != self.asset_catalog_snapshot.revision):
            # A direct caller may provide a fresh per-turn snapshot without
            # going through BrainPipeline. Keep the prompt and structured body
            # on exactly the same catalog revision.
            self.set_asset_catalog(request.asset_catalog)
        def parse(value):
            from jsonschema import Draft202012Validator, ValidationError as SchemaValidationError
            compact = self.understanding_wire_format == "compact_v1"
            layout_bindings = {}
            try:
                if fusion:
                    from .fusion_domains import decode_output
                    from .fusion_roles import UnlistedNoun
                    try:
                        wire_schema = stage_request.schema
                        if robot and facts is not None:
                            from ..v4.truth import restore
                            from .fusion_domains import robot_request
                            visual_targets = {}
                            value, layers, views = restore(value, wire_schema, facts, visual_targets=visual_targets)
                            wire_schema = robot_request(request, compact, literals=stage_request.literals)[2]
                        value = decode_output(request.route_hint, wire_schema, value, compact,
                                              preserve_omissions=request.preserve_omissions,
                                              group_counts=request.scene_context.get("focused_member_counts"),
                                              layout_context=request.scene_context, layout_bindings=layout_bindings)
                    except UnlistedNoun as noun:
                        value = noun.clarification(request.instruction, request.route_hint)
                    except SchemaValidationError as exc:
                        if compact and request.route_hint == "scene_edit":
                            from .edit_roles import duplicate_effect
                            if issue := duplicate_effect(exc):
                                raise QwenProviderError(issue, code=issue) from exc
                        raise
                    if compact and request.route_hint == "scene_edit":
                        from .edit_roles import expand_references
                        expand_references(value, request.scene_context)
                elif compact:
                    # Legacy mixed envelopes and fixture adapters have their
                    # own compatibility grammar, not a sealed U domain.
                    from .understanding_wire import decode
                    if request.asset_catalog is not None:
                        Draft202012Validator(stage_request.schema).validate(value)
                    value = decode(value)
            except (SchemaValidationError, ValueError, KeyError, TypeError) as exc:
                raise QwenProviderError(str(exc), code="provider_output_schema_invalid") from exc
            if compact:
                self.last_raw_values["task_understanding_canonical"] = deepcopy(value)
                self.last_raw_text["task_understanding_canonical"] = json.dumps(value, ensure_ascii=False)
            if not fusion:
                value = legacy_understanding.adapt(value, request)
            if robot or request.asset_catalog is not None or request.scene_context.get("focus"):
                from .request_schema import validate_reference_authority
                value = validate_reference_authority(value, request.instruction,
                    grant=stage_request.literals.references if fusion else None,
                    whole_edits=fusion and compact and request.route_hint == "scene_edit",
                    markers=request.scene_context.get("focus_markers"), focus=request.scene_context.get("focus"))
            if layout_bindings:
                # Inventory is an opaque set reference, not model-supplied
                # scene IDs. Bind only after checking every emitted selector.
                for role in value["arrangement_spec"]["members"]:
                    role["scene_object_ids"] = layout_bindings[role["entity_id"]]
            if fusion:
                from .fusion_roles import ROLE_DOMAINS, parse_turn
                if compact and subject_kind:
                    from ..context_v3.binding import resolve_mechanism_subject
                    value = resolve_mechanism_subject(value, subject_kind)
                turn = parse_turn(value, request.instruction,
                                  explicit_roles=compact and request.route_hint in ROLE_DOMAINS)
            else:
                turn = parse_qwen_turn(value, request.instruction)
            if fusion:
                from .fusion_domains import check_creation, validate_named_scope, validate_turn
                validate_turn(request.route_hint, turn)
                if robot:
                    from .fusion_domains import check_actor_order
                    try:
                        check_actor_order(turn, stage_request.literals.actors)
                    except ValueError as exc:
                        raise QwenProviderError(str(exc), code="explicit_actor_order_mismatch") from exc
                if not robot and (turn.scene_edit or turn.scene_query):
                    try:
                        validate_named_scope((turn.scene_edit or turn.scene_query).entities, request.asset_catalog)
                    except ValueError as exc:
                        raise QwenProviderError(str(exc), code="concrete_name_category_conflict") from exc
                if request.route_hint == "scene_edit" and (problem := check_creation(turn, stage_request.literals)):
                    raise QwenProviderError(problem, code=problem)
                if compact:
                    from ..semantics.attribute_evidence import verify_attributes
                    problem = verify_attributes(turn.scene_edit or turn.scene_query or turn.task_intent, request,
                                                turn.role_exclusions)
                    if problem:
                        raise QwenProviderError(problem, code=problem)
            if robot:
                if facts is not None and turn.task_intent:
                    for i, op in enumerate(turn.task_intent.operations, 1):
                        op.mechanism_layer = layers.get(f"op-{i}")
                        if i in visual_targets:
                            from ..contracts.task_intent import VisualTarget
                            op.visual_target = VisualTarget.model_validate(visual_targets.pop(i))
                    if visual_targets:
                        raise ValueError("visual_operation_lost")
                    for entity in turn.task_intent.entities:
                        entity.view_index = views.get(entity.entity_id)
                return turn
            if not (fusion and compact):
                from ..semantics.layout_membership import preserve_ordering
                turn = preserve_ordering(turn, request)
            color_evidence = []
            if not (fusion and compact):
                from ..semantics.attribute_evidence import preserve_edit_colors
                turn, color_evidence = preserve_edit_colors(turn, request)
            if color_evidence:
                self.last_raw_text["task_understanding_color_evidence"] = json.dumps(color_evidence, ensure_ascii=False)
            else:
                self.last_raw_text.pop("task_understanding_color_evidence", None)
            if request.asset_catalog is not None:
                self._validate_live_asset_choices(value, request)
            return turn
        stage_request = self.build_understanding_request(request)
        try:
            return self._call_request(stage_request, parse)
        except QwenProviderError as exc:
            previous = self.last_raw_values.get("task_understanding", {})
            compact = self.understanding_wire_format == "compact_v1"
            if fusion and exc.code in {"task_understanding_attribute_unbound", "task_understanding_attribute_conflict"}:
                source = json.loads(stage_request.content)
                source.update(previous_output=previous, validation_error=exc.code)
                return self._call_request(replace(stage_request, content=prompt_payload(source),
                    prompt=stage_request.prompt + "\n核对原句各名词的颜色修饰及对应角色。按上面的协议保留筛选、排除、"
                    "创建或改色的区别，保留其他条件，重新输出完整结果。"), parse, retry_index=1, retry_reason=exc.code)
            if fusion and request.route_hint == "scene_query" and exc.code == "model_output_truncated":
                # Never concatenate a truncated JSON document or use an old
                # answer. Retry exactly once under the original closed grammar.
                return self._call_request(replace(stage_request,
                    prompt=stage_request.prompt + "\n仅返回一个完整查询表达式，不展开或重复匹配结果。",
                    max_completion_tokens=min(self.planner_max_completion_tokens,
                                              2 * stage_request.max_completion_tokens)),
                    parse, retry_index=1, retry_reason=exc.code)
            if fusion and robot and exc.code == "explicit_actor_order_mismatch":
                source = json.loads(stage_request.content)
                source.update(previous_output=previous, validation_error=exc.code,
                              explicit_actors_in_text=stage_request.literals.actors)
                return self._call_request(replace(stage_request, content=prompt_payload(source),
                    prompt=stage_request.prompt+"\n按指令中明确的动作、目标和执行手重新给出完整任务。"),
                    parse, retry_index=1, retry_reason=exc.code)
            if fusion and exc.code == "duplicate_edit_effect":
                # Don't execute a deduplicated guess. A second participant
                # may be missing, or this may genuinely require clarification.
                source = json.loads(stage_request.content)
                source.update(previous_output=previous, validation_error=exc.code)
                return self._call_request(replace(stage_request, content=prompt_payload(source),
                    prompt=stage_request.prompt + "\n同一步中相同操作重复。根据原句核对每个目标及数量，"
                    "每项效果只写一次，保留不同目标和落点。无法确定时澄清。"),
                    parse, retry_index=1, retry_reason=exc.code)
            if (fusion and request.route_hint == "scene_edit" and request.asset_catalog is not None
                    and exc.code in {"asset_catalog_key_invalid", "unrequested_creation_color",
                                     "duplicate_creation_target", "explicit_creation_quantity_mismatch",
                                     "creation_requires_finite_count", "concrete_name_category_conflict"}):
                source = json.loads(stage_request.content)
                source.update(previous_output=previous, validation_error=str(exc)[:300])
                correction = (
                    "\n根据原指令和本次目录重新给出完整编辑。所选资产的键与规范名必须对应同一项，"
                    "每个新增实体只用一个 add，数量写在实体中。不同落点分配不同实体。"
                    "保留正确的方向、数量和操作。没有颜色要求时使用默认外观。"
                    "按名称前的颜色筛选原对象，目标是颜色时修改属性，目标是新物体时才替换。"
                    "目录中找不到符合要求的资产时请求澄清。")
                return self._call_request(replace(stage_request, prompt=stage_request.prompt+correction,
                    content=prompt_payload(source)), parse, retry_index=1, retry_reason=exc.code)
            operations = previous.get("o" if compact else "operations", []) if isinstance(previous, dict) else []
            from ..contracts.task_intent import TaskType
            issue = getattr(exc.__cause__, "issue", None)
            detail = [str(exc)]
            details = (issue.details or {}) if issue else {}
            # Schema failures from BrainError may wrap validation errors in
            # another "details" node. Do not include echoed user data in this
            # decision or mistake a quoted error name for a provider failure.
            while isinstance(details, dict):
                detail.extend(err.get("msg", "") for err in details.get("errors", [])
                              if isinstance(err, dict))
                if not fusion:
                    break
                details = details.get("details")
            measurement_errors = " ".join(detail)
            if fusion:
                from .fusion_domains import reference_repair
                repair = reference_repair(request.route_hint, previous, compact, measurement_errors)
                if repair:
                    reason, hint = repair
                    source = json.loads(stage_request.content)
                    source.update(previous_output=previous, validation_error=reason)
                    return self._call_request(replace(stage_request,
                        prompt=stage_request.prompt + "\n" + hint + "保留原指令约束，重新输出完整结果。",
                        content=prompt_payload(source)), parse, retry_index=1, retry_reason=reason)
            if (robot or request.asset_catalog is not None) and any(key in measurement_errors for key in (
                    "placement_offset_evidence_missing", "measurement_binding_mismatch",
                    "measurement_source_mismatch", "measurement_normalization_mismatch", "placement_offset_basis_mismatch")):
                self.last_raw_values["measurement_rejected"] = deepcopy(previous)
                source = json.loads(stage_request.content)
                source.update(previous_output=previous, validation_error=measurement_errors)
                from .understanding_wire import FIELDS
                key = lambda name: FIELDS[name] if compact else name
                offset_path = f"{key('offset')}.{key('measurement')}"
                correction = (
                    "Return the complete corrected response. Bind each explicit length to its clause and operation. "
                    f"Use {key('placement_target')}.{offset_path} for robot placement or "
                    f"{key('placement_goal')}.{offset_path} for an edit. Set the offset's {key('basis')} "
                    "to center_to_center for a distance between centers, edge_to_edge for a gap between edges, "
                    "or reference_boundary for the default distance from the reference boundary."
                )
                if fusion:
                    endpoint = (f"{key('placement_target')}.{offset_path}" if robot
                                else f"{key('placement_goal')}.{offset_path}" if compact
                                else f"{key('placement_offset')}.{key('measurement')}")
                    citation = ("Copy only the original length phrase including the unit."
                                if compact else "Provide the phrase, unit, number and operation ID.")
                    correction = (f"Reissue the complete task. {citation} For an endpoint offset use {endpoint}. "
                                  "Use center_to_center for center distance or edge_to_edge for a clear gap.")
                return self._call_request(replace(stage_request, prompt=stage_request.prompt+"\n"+correction,
                    content=prompt_payload(source)), parse, retry_index=1, retry_reason="measurement_binding_invalid")
            cooperative = {kind.value for kind in TaskType if kind.dual_recipe}
            if ((robot or request.scene_context.get("task_recipes")) and exc.code == "semantic_protocol_error"
                    and any(isinstance(op, dict) and op.get("op" if compact else "operation") in cooperative
                            for op in operations)):
                # Preserve the rejected U output for diagnostics. Ask U again
                # with its semantic error; Python must never invent entities.
                self.last_raw_values["cooperative_understanding_rejected"] = previous
                cause = getattr(exc.__cause__, "issue", None)
                reason = cause.details if cause and cause.details else str(exc)
                correction = ("上次协作任务的对象或目标无效。请重新输出完整 JSON。一个完整协作目标"
                              "只对应一项配方。每个对象引用必须在同一回答的实体数组声明。"
                              "“各自放回原位”由控制端绑定，省略具体放回点。")
                content = json.loads(stage_request.content)
                content.update(previous_output=previous, validation_error=str(reason))
                return self._call_request(replace(stage_request, prompt=stage_request.prompt + "\n" + correction,
                                                  content=prompt_payload(content)), parse,
                                          retry_index=1, retry_reason="cooperative_semantic_invalid")
            # A live v3.1 response must explicitly choose an OLS asset for
            # every add/replace operation.  Qwen occasionally emits an
            # otherwise valid edit while omitting that array.  Give it one
            # bounded, schema-identical repair turn; never infer an asset in
            # Python because doing so would make a stale catalog authoritative.
            if request.asset_catalog is None or exc.code != "asset_choice_missing":
                raise
            repair_prompt = stage_request.prompt + (
                "\n\n上一轮输出缺少 asset_choices。请重新输出完整的 task_understanding.v3.1 JSON："
                "scene_edit 中每一个 operation=add 或 operation=replace 都必须有一个"
                "asset_choices 项，entity_id 必须与实体一致，asset_key 必须来自本次 OLS 资产目录。"
                "不要省略其他必填字段，不要解释文字，只返回 JSON。"
            )
            if self.understanding_wire_format == "compact_v1":
                selection = ("为每条创建动作提供一个对应的目录项。add 的资产对应 t，replace 对应 rp。" if fusion
                             else "se.ch 必须为每个 add/replace 实体提供 id 和 ak，ak 必须来自目录。")
                repair_prompt = stage_request.prompt + (
                    f"\n上一轮缺少资产选择。只返回同一 {stage_request.schema['anyOf'][0]['properties']['v']['const']} JSON；"
                    f"{selection}"
                    "保留全部必要操作信息，不输出旧协议字段。"
                )
            return self._call_request(replace(stage_request, prompt=repair_prompt), parse,
                                      retry_index=1, retry_reason="asset_choice_missing")
    def resolve_follow_up(self, text, previous):
        """Resolve language goals without handing old commands or Scene evidence to the model."""
        from importlib.resources import files
        from .failure_context import continuation_contract, read_continuation
        # Superseded language is not part of the current goal. Offer an
        # opaque undo action instead of four competing sets of constraints.
        visible = dict(previous)
        prior = visible.pop("prior_wording", [])
        restorable = ()
        if prior and previous.get("state") == "planned_only":
            if prior[-1].get("answers"):
                # A bare instruction with separately confirmed answers needs
                # a semantic revision before it can be replayed safely.
                visible["prior_wording"] = prior[-1:]
            else:
                restorable = prior[-1]["remaining"]
        # Do not offer an operation on the ENTIRE group to a reply with
        # no sequencing evidence. The model alone identifies the member.
        priority = bool(re.search(r"先|优先|打头|开头|率先|\b(?:first|prioriti[sz]e|start with|begin with)\b", text, re.I))
        contract = continuation_contract(previous, restorable=bool(restorable), priority=priority, text=text)
        template = ("fusion_pending_revision.txt" if previous.get("state") == "planned_only"
                    else "fusion_follow_up.txt")
        schema = contract.json_schema()
        rules = files("robot_agent_brain.models.prompt_templates")
        prompt = rules.joinpath(template).read_text(encoding="utf-8")
        if "_Reaffirm" in schema.get("$defs", {}):
            prompt += ("\n上一目标尚未执行，参与对象已经选定。明确肯定原选择、要求用之前选中的同一对象"
                       "继续原动作，且没有改变任何条件，选 keep_choice。status 仅用于询问进度或执行结果。"
                       "confirmation 必须原样摘录 current 中肯定原选择或要求照旧做的动作短语。"
                       "改变属性、动作或位置必须表达新要求。只给代词或位置没有确认或动作时用 unresolved_goal。")
        if "{order_change}" in prompt:
            order = (rules.joinpath("fusion_order.txt").read_text(encoding="utf-8").strip()
                     if "_Reorder" in schema.get("$defs", {}) else "")
            if "_Permute" in schema.get("$defs", {}):
                order = ("• 只调整先后用 reorder。remaining 中的每项都已经绑定了对象和完整去向，"
                         "new_order 按所需顺序列出原动作序号，从 1 开始，每项恰好一次。"
                         "若还要改变成员、动作或去向则用 revise。")
            prompt = prompt.replace("{order_change}", order)
        if "_SetSeparation" in schema.get("$defs", {}):
            prompt += ("\n上一轮相对位置已提交。follow_up 时按下列优先级填写 distance_is："
                       "\n1. 询问距离或可行性用 query。改变对象、参照物、方位或同时做别的操作用 other。"
                       "平移多少用 travel，增减多少（farther / closer）用 increment。"
                       "这些都要在 instruction 写出本轮完整目标，保留所有动作和条件。"
                       "\n2. 只有本轮唯一要求是给原来同一对物体沿原方向指定最终距离，才仅填距离基准。"
                       "空隙、留出的间隔、space between、clearance 用 edge_to_edge，中心距 center_to_center，"
                       "参照物外边界起算 reference_boundary，未说明基准用 final_default。"
                       "\nstatus 只询问任务完成情况。不要向用户展示协议字段。")
        elif previous.get("relative_placement"):
            prompt += ("\n现场属性、位置、间隔或可行性的问题是场景查询。若依赖上轮对象，选 follow_up，"
                       "instruction 补齐对象并保留疑问，不能改成执行动作。status 只能回答任务进度。")
        if priority and visible.get("shared_action_member_count"):
            prompt += ("\n共有动作包含多个待搬成员。若只指定优先处理哪个成员，选 member_first，"
                       "first 只描述该成员在组内的位置，目的地和全组成员都不变。"
                       "仅取一件、另选目的地则用 revise。")
        if visible.get("editable_selection"):
            prompt += ("\n只纠正 answers 中 editable_selection 指定的那项筛选时，选 reselect，"
                       "保留其他条件。color 原样摘录本轮颜色词。rank 是候选之间的最值，region 是原桌面区域，"
                       "按 criterion 填写并用 quote 摘录原话。"
                       "更换物体类别、改变动作、数量或放置位置时用 revise。")
        return self._call("dialogue_follow_up", prompt,
            prompt_payload({"previous": visible, "current": text}), schema,
            lambda raw: read_continuation(contract, raw, text, active_clauses=visible.get("remaining", ()),
                                          previous_clauses=restorable,
                                          english=not re.search(r"[\u3400-\u9fff]", text)),
            max_completion_tokens=self.planner_max_completion_tokens)

    @timed("recovery.qwen", component="brain.models")
    def recover_failure(self, request: FailureContextRequest) -> FailureContextDecision:
        """Run the isolated failure-context.v1 round.

        It intentionally has a separate stage and prompt; normal task
        understanding history is never appended to this request and the
        result is still subject to ``RecoveryGuard`` before reattachment.
        """
        from importlib.resources import files
        fusion = self.fusion_router is not None
        name = "fusion_revision.txt" if fusion else "failure_context_v1.txt"
        template = files("robot_agent_brain.models.prompt_templates").joinpath(name)
        prompt = template.read_text(encoding="utf-8")
        from .failure_context import expand_revision
        data = request.model_dump(mode="json")
        if fusion:
            # Prefix = prior history. Last and only current utterance is
            # the one whose speech act is being classified.
            data["current_user_text"] = data.pop("current_user_text")
        content = json.dumps(data, ensure_ascii=False, sort_keys=not fusion)

        def parse_response(raw):
            if fusion:
                return expand_revision(raw, request, schema=schema)
            return FailureContextDecision.model_validate(raw)
        schema = failure_context_wire_schema(fusion=fusion, current_text=request.current_user_text,
                                            allow_append="append_task" in request.allowed_recovery_actions)
        return self._call("failure_context", prompt, content, schema,
                          parse_response,
                          max_completion_tokens=min(self.planner_max_completion_tokens, 1024),
                          response_format="json_schema" if self.structured_output else "json_object")

    def _understanding_payload(self, request: TaskUnderstandingRequest) -> dict[str, Any]:
        """Serialize the complete first-stage request, not just user text."""
        catalog = request.asset_catalog or self.asset_catalog_snapshot
        value = request.model_dump(mode="json", exclude_none=True, exclude={"asset_catalog"})
        if catalog is not None:
            value["catalog_revision"] = catalog.revision
        return value

    @staticmethod
    def _validate_live_asset_choices(value: dict[str, Any], request: TaskUnderstandingRequest) -> None:
        """Validate model-selected OLS keys against the exact turn snapshot."""
        # A request carrying a catalog is a live v3.1 turn.  Do not silently
        # accept the old v3 envelope here: doing so would bypass asset-choice
        # validation and let the legacy resolver reinterpret names (for
        # example cup -> mug) after Qwen has answered.  Replay/fake callers
        # without a request-scoped catalog remain on the compatibility path.
        if not isinstance(value, dict):
            raise QwenProviderError("task_understanding response must be an object",
                                    code="provider_output_schema_invalid")
        protocol = value.get("protocol_version")
        if protocol != "task_understanding.v3.1":
            # A request carrying a catalog is a live call.  Missing, old, and
            # unknown protocol markers are all rejected before any edit can
            # reach the scene pipeline.  Historical replay callers do not
            # carry a request-scoped catalog and remain on the explicit
            # compatibility path in ``understand_turn``.
            raise QwenProviderError(
                "live task_understanding requires protocol_version=task_understanding.v3.1",
                code="provider_output_schema_invalid")
        if value.get("turn_kind") != "scene_edit" or value.get("status", "accepted") != "accepted":
            return
        payload = value.get("scene_edit")
        if not isinstance(payload, dict):
            return
        choices = payload.get("asset_choices") or []
        if not isinstance(choices, list):
            raise QwenProviderError("scene_edit.asset_choices must be an array", code="provider_output_schema_invalid")
        by_entity = {}
        entities = {
            item.get("entity_id"): item for item in (payload.get("entities") or [])
            if isinstance(item, dict) and isinstance(item.get("entity_id"), str)
        }
        for index, item in enumerate(choices):
            if not isinstance(item, dict) or not isinstance(item.get("entity_id"), str) or not isinstance(item.get("asset_key"), str):
                raise QwenProviderError(f"scene_edit.asset_choices[{index}] is invalid", code="provider_output_schema_invalid")
            entity_id, key = item["entity_id"], item["asset_key"]
            if entity_id in by_entity:
                raise QwenProviderError(f"duplicate asset choice: {entity_id}", code="provider_output_schema_invalid")
            catalog_item = request.asset_catalog.model_by_key(key)
            if catalog_item is None:
                raise QwenProviderError(f"asset_key_not_in_catalog:{key}", code="asset_catalog_key_invalid")
            if not catalog_item.selectable_for_add:
                raise QwenProviderError(f"asset_not_selectable_for_scene_edit:{key}", code="asset_catalog_key_invalid")
            entity = entities.get(entity_id)
            if entity is None:
                raise QwenProviderError(f"asset_choice_unknown_entity:{entity_id}", code="provider_output_schema_invalid")
            semantic_name = entity.get("semantic_name")
            entity_tags = entity.get("tags") or []
            if isinstance(semantic_name, str) and semantic_name.strip():
                # Legacy path: semantic_name must match catalog name
                if semantic_name.casefold() != catalog_item.name.casefold():
                    raise QwenProviderError(
                        f"asset_choice_name_mismatch:{entity_id}:{semantic_name}!={catalog_item.name}",
                        code="asset_catalog_key_invalid")
            elif entity_tags:
                # Tag-based path: verify at least one tag overlaps with catalog item tags
                catalog_tags = {t.strip().casefold() for t in catalog_item.tags}
                entity_tag_set = {t.strip().casefold() for t in entity_tags}
                if not catalog_tags & entity_tag_set:
                    raise QwenProviderError(
                        f"asset_choice_tag_mismatch:{entity_id}:tags={entity_tags}!={catalog_item.tags}",
                        code="asset_catalog_key_invalid")
            by_entity[entity_id] = key
        required = []
        for op in payload.get("operations") or []:
            if not isinstance(op, dict):
                continue
            if op.get("operation") == "add":
                required.append(op.get("target"))
            elif op.get("operation") == "replace":
                required.append(op.get("replacement_entity"))
        missing = [item for item in required if item and item not in by_entity]
        if missing:
            raise QwenProviderError("missing asset choice for: " + ",".join(missing), code="asset_choice_missing")
        allowed = {item for item in required if item}
        extra = sorted(set(by_entity) - allowed)
        if extra:
            raise QwenProviderError("asset choice has no add/replace operation: " + ",".join(extra),
                                    code="provider_output_schema_invalid")

    @timed("qwen.task_decomposition", component="brain.models")
    def decompose(self, request):
        """Collect a source-verified complete plan before returning any steps."""
        if self.fusion_router is not None:
            return self.decompose_group([request])[0]
        self.last_decomposition_pages = []
        return self._read_clause_pages(request)

    def decompose_group(self, requests):
        """Route all new clauses once, even after a deferred user addition.

        Each original message owns its spans and pagination cursor. Keeping
        the repair separate lets the caller validate its scope before
        appending user-authorized goals to the previously locked suffix.
        """
        from ..contracts.decomposition import Subtask, TaskDecomposition
        if self.fusion_router is None or not requests:
            raise ValueError("invalid_routing_input")
        self.last_decomposition_pages = []
        groups = [self._read_clause_pages(req, message=n)
                  for n, req in enumerate(requests, 1)]
        clauses = [step.instruction for group in groups for step in group]
        try:
            kinds = self.decide_routes(clauses)
        finally:
            self.last_decomposition_pages[-1]["decisions"] = list(self.fusion_router.calls)
        if len(kinds) != len(clauses):
            raise ValueError("router_cardinality_mismatch")
        cursor = iter(kinds)
        return [TaskDecomposition(steps=[
            Subtask(instruction=step.instruction, kind=next(cursor)) for step in group
        ]) for group in groups]

    def _read_clause_pages(self, request, *, message=None):
        from .prompts import TASK_DECOMPOSITION_PROMPT
        from ..contracts.decomposition import TaskDecomposition
        from .task_decomposition import (DecompositionClarification, parse_decomposition,
                                         source_complete, source_spans, task_decomposition_wire_schema)

        text = request.instruction
        split_only = self.fusion_router is not None
        prompt = ((Path(__file__).parent / "prompt_templates/fusion_split.txt").read_text(encoding="utf-8")
                  if split_only else TASK_DECOMPOSITION_PROMPT)
        accepted, confirmed = [], []
        cursor, limit, repair = 0, None, None
        budget = self.planner_max_completion_tokens
        while True:
            page = {"instruction": text} if split_only else request.model_dump(mode="json", exclude_none=True)
            if cursor or limit:
                page.update(confirmed_steps=confirmed, covered_to=cursor, remaining=text[cursor:],
                            page_limit=limit)
            if repair:
                page["correction"] = repair
            whole = split_only and not cursor and not limit
            def parse(value):
                if isinstance(value, dict) and set(value) == {"question"}:
                    question = value["question"]
                    if isinstance(question, str) and question.strip():
                        return question.strip(), []
                    raise ValueError("decomposition_question_empty")
                from .task_decomposition import SplitPage
                if whole and isinstance(value, dict) and set(value) == {"single"} and value["single"] is True:
                    # Forward the entire unmodified sentence by construction.
                    # Not available for any continuation or limited page.
                    value = {"steps": [{"instruction": text}]}
                plan = SplitPage.model_validate(value) if split_only else parse_decomposition(value)
                if limit and len(plan.steps) > limit:
                    raise ValueError("decomposition_page_limit_exceeded")
                from .task_decomposition import bind_qualifiers, nominal_fragment
                spans = source_spans(text, plan.steps, cursor)
                if split_only:
                    return bind_qualifiers(text, plan, spans, cursor)
                if any(nominal_fragment(step.instruction, self.asset_catalog_snapshot)
                       for i, step in enumerate(plan.steps) if i or cursor):
                    raise ValueError("coordinated noun has no action: keep it with its governing verb in one original clause")
                return plan, spans

            attempt = {"covered_from": cursor, "page_limit": limit}
            if message is not None:
                attempt["source_message"] = message
            self.last_decomposition_pages.append(attempt)
            try:
                plan, spans = self._call("task_decomposition", prompt,
                    prompt_payload(page), task_decomposition_wire_schema(limit, split_only=split_only, allow_single=whole), parse,
                    max_completion_tokens=budget, retry_index=int(repair is not None),
                    retry_reason=repair)
            except QwenProviderError as exc:
                cause = exc.__cause__
                if "model_output_truncated" in str(exc) and limit != 1:
                    limit = max(1, limit // 2 if limit else budget // 90)
                    repair = "输出被截断。只返回本页允许数量以内的完整步骤，从 remaining 起点开始。"
                    continue
                if repair is None and (isinstance(cause, ValueError) or exc.code == "model_output_not_json"):
                    repair = str(exc)
                    continue
                if "model_output_truncated" in str(exc):
                    code = "decomposition_output_truncated"
                elif isinstance(cause, ValueError):
                    code = "decomposition_source_or_schema_invalid"
                else:
                    code = exc.code
                raise QwenProviderError(f"{code}: {exc}", code=code) from exc
            finally:
                attempt.update(call=dict(self.calls[-1]) if self.calls else {},
                               response=self.last_raw_text.get("task_decomposition"))
            if isinstance(plan, str):
                # An isolated anaphoric clause can go through normal semantic
                # grounding. U still clarifies if the actual binding is ambiguous.
                if (not split_only and not cursor and request.scene_context.get("reference_context")
                        and not re.search(r"[,，;；。](?=.)|然后|并(?:把|将|且)|再把|接着|随后|同时|(?:却|但|且)(?:要|必须)|\b(?:then|but|and)\b", text.strip(), re.I)):
                    return None
                raise DecompositionClarification(plan)
            for step, (start, end) in zip(plan.steps, spans):
                accepted.append(step)
                confirmed.append({"step": len(accepted), "start": start, "end": end,
                                  **step.model_dump(mode="json")})
            cursor = spans[-1][1]
            attempt.update(covered_to=cursor, steps=confirmed[-len(spans):])
            if source_complete(text, cursor):
                if split_only:
                    return accepted
                return TaskDecomposition(steps=accepted)
            repair = None

    def plan(self, request: SkillPlanningRequest) -> SkillPlanLLMOutput:
        content = {**request.context.model_dump(mode="json", exclude_none=True), "skills": request.skill_catalog}
        budget = min(self.planner_max_completion_tokens, 384 + 128 * max(len(request.context.operations), 1))
        try:
            return self._call("skill_planning", SKILL_PLANNING_PROMPT, prompt_payload(content),
                              SkillPlanLLMOutput.model_json_schema(), SkillPlanLLMOutput.model_validate,
                              max_completion_tokens=budget)
        except QwenProviderError as exc:
            # Qwen/llama-server may finish a valid structured plan exactly at the small
            # operation-derived budget (512 for one pick-and-place).  A bounded retry prevents
            # an otherwise valid task from becoming a provider failure while preserving strict
            # JSON/schema validation and the original failed call in diagnostics.
            if "model_output_truncated" not in str(exc) or budget >= self.planner_max_completion_tokens:
                raise
            retry_budget = min(self.planner_max_completion_tokens, max(budget * 2, 1024))
            return self._call("skill_planning", SKILL_PLANNING_PROMPT, prompt_payload(content),
                              SkillPlanLLMOutput.model_json_schema(), SkillPlanLLMOutput.model_validate,
                              max_completion_tokens=retry_budget)

    @timed("qwen.skill_planning", component="brain.models")
    def plan_atomic(self, context, validate=None):
        """Ask for the control atomic-skill command list.

        The wire schema can constrain each skill's parameters. Only the
        grounded task and current state establish a valid sequence. Quote
        any structural or planning violation back at most once.
        """
        from ..contracts.commands_atomic import AtomicCommandDraft

        def parse(value):
            draft = AtomicCommandDraft.model_validate(value)
            if validate is not None:
                validate(draft)
            return draft

        stage_request = self.build_atomic_planning_request(context)
        prompt, tokens = stage_request.prompt, stage_request.max_completion_tokens
        retry_reason = None
        for attempt in range(2):
            try:
                return self._call_request(
                    replace(stage_request, prompt=prompt, max_completion_tokens=tokens),
                    parse,
                    retry_index=attempt, retry_reason=retry_reason,
                )
            except QwenProviderError as exc:
                truncated = "model_output_truncated" in str(exc)
                retry_reason = "model_output_truncated" if truncated else exc.code
                if attempt or not (truncated or exc.code in ATOMIC_OUTPUT_CODES
                                   or exc.code.startswith("atomic_plan_")):
                    raise
                if truncated:
                    retry = min(self.planner_max_completion_tokens, max(tokens * 2, 1024))
                    if retry <= tokens:
                        raise
                    tokens = retry
                else:
                    prompt = stage_request.prompt + (
                        "\n\n上一轮输出不被接受：" + str(exc) +
                        "\n请严格按规范重新输出一份完整文档，只返回 {\"commands\":[...]} JSON，"
                        "不要解释文字。使用上方单臂技能规范与本轮实测机构状态，"
                        "参数只用规范表格里列出的名字，target 只用给定场景 ID 或 home/end_effector"
                        "（lift_up/pull/push 不写 target），put 的 relation 只在任务要求侧向落点时写，"
                        "不要写 distance_m（由 Brain 回填），"
                        "检查每次 pick 前夹爪是否为空，并按技能规范完成交互。")

    def plan_layout(self, request):
        from .layout_planning import LayoutPlanningRequest, LayoutPatternDraft
        from .prompts import LAYOUT_PLANNING_PROMPT
        request = LayoutPlanningRequest.model_validate(request)
        return self._call("layout_planning", LAYOUT_PLANNING_PROMPT,
                          prompt_payload(request.model_dump(mode="json")),
                          LayoutPatternDraft.model_json_schema(), LayoutPatternDraft.model_validate,
                          max_completion_tokens=self.planner_max_completion_tokens)

    def plan_layout_centers(self, request):
        from .layout_planning import LayoutCenterDraft, duplicate_center_repair
        from .prompts import LAYOUT_CENTERS_PROMPT
        apply = LayoutCenterDraft.model_validate
        prompt = LAYOUT_CENTERS_PROMPT
        payload = request.model_dump(mode="json", exclude_none=True)
        count = request.requested_count
        if self.fusion_router is not None and (patch := duplicate_center_repair(request)):
            from .prompts import _load_prompt
            indices, free, apply = patch
            payload["correction"]["available_centers"] = free
            payload["correction"]["output_count"] = count = len(indices)
            prompt = _load_prompt("fusion_layout_repair.txt")
        schema = LayoutCenterDraft.model_json_schema()
        schema["required"] = ["composition", "centers"]
        # Homogeneous arrays avoid tuple/prefixItems grammar backend differences.
        schema["properties"]["centers"] = {
            "type": "array", "minItems": count, "maxItems": count,
            "items": {"type": "array", "minItems": 2, "maxItems": 2,
                      "items": {"type": "number", "minimum": 0, "maximum": 1}}}
        if request.correction and (available := payload["correction"].get("available_centers")):
            # Enumerate coordinate pairs, never an ordered shape. Each slot
            # remains a separate model choice and is subsequently validated.
            schema["properties"]["centers"]["items"] = {"enum": available}
        self.last_raw_values.pop("layout_planning", None)
        self.last_raw_text.pop("layout_planning", None)
        try:
            return self._call("layout_planning", prompt, prompt_payload(payload),
                              schema, apply,
                              max_completion_tokens=self.planner_max_completion_tokens)
        finally:
            self.last_raw_values.setdefault("layout_center_attempts", []).append(
                {"input": payload, "output": self.last_raw_values.get("layout_planning")})
            self.last_raw_text["layout_center_attempts"] = json.dumps(
                self.last_raw_values["layout_center_attempts"], ensure_ascii=False)

    def assign_arms(self, request):
        from .arm_assignment import ArmAssignmentRequest
        from ..planning.arm_assignment import ArmAssignmentOutput, validate_assignment_output
        from .prompts import ARM_ASSIGNMENT_PROMPT
        request = ArmAssignmentRequest.model_validate(request)
        distances = request.pour_image_distances()
        content = [{"type": "text", "text": prompt_payload({**request.model_dump(mode="json"),
            **({"pour_role_comparison": distances} if distances else {}),
            "image_evidence": request.frame.model_dump(mode="json", exclude={"rgb", "depth", "segmentation"})})},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," +
                base64.b64encode(request.frame.rgb).decode("ascii")}}]
        def parse(value):
            output = ArmAssignmentOutput.model_validate(value)
            if output.status == "assigned":
                validate_assignment_output(output, operation_ids=[op.operation_id for op in request.operations],
                    locked_arms={op.operation_id: op.locked_arm for op in request.operations if op.locked_arm},
                    both_required=request.both_required,
                    ordered_operations=[op.operation_id for op in request.operations])
            return output
        return self._call("arm_assignment", ARM_ASSIGNMENT_PROMPT, content,
                          ArmAssignmentOutput.model_json_schema(), parse,
                          max_completion_tokens=self.planner_max_completion_tokens)

    def select_dual_recipes(self, *, instruction, operation, bindings, primary_arm, eligible_recipes):
        from ..planning.cooperative_tasks import RecipeSelection
        prompt = ("根据已绑定的用户目标和能力选择可用任务配方，保持目标完整与先后关系。"
                  "只返回 recipes 名称序列。配方的展开、分臂依赖和现场可达性由程序处理。")
        payload = {"instruction": instruction, "operation": operation.model_dump(mode="json", exclude_none=True),
                   "bindings": bindings, "primary_arm": primary_arm, "eligible_recipes": eligible_recipes}
        schema = RecipeSelection.model_json_schema()
        schema["properties"]["recipes"]["items"]["enum"] = eligible_recipes
        return self._call("dual_operation_planning", prompt, prompt_payload(payload), schema,
                          RecipeSelection.model_validate, max_completion_tokens=128)

    def plan_dual_operations(self, request):
        from .dual_operation_planning import DualOperationPlanningRequest
        from ..contracts.dual_skill_draft import DualSkillDraft
        from .prompts import ATOMIC_MULTI_ARM_RULES_PROMPT
        request = DualOperationPlanningRequest.model_validate(request)
        def parse(value):
            draft = DualSkillDraft.model_validate(value)
            draft.steps_for(operation.operation_id for operation in request.operations)
            return draft
        return self._call("dual_operation_planning", self.dual_atomic_skill_prompt,
                          prompt_payload(request.model_dump(mode="json")),
                          DualSkillDraft.model_json_schema(), parse,
                          max_completion_tokens=self.planner_max_completion_tokens)

    def plan_dual(self, request):
        raise ValueError("unsupported_protocol_version: staged_dual_v3_retired")

    def detect(self, frame: CameraFrame, entities: list[VisionEntity]) -> VisionGroundingOutput:
        return self._call_request(
            self.build_vision_request(frame, entities),
            VisionGroundingOutput.model_validate,
        )


def _task_intent_from_v3(value: dict[str, Any], instruction: str) -> TaskIntent:
    """Convert the canonical route-aware response for legacy callers."""
    turn = parse_qwen_turn(value, instruction)
    if turn.task_intent is None:
        raise ValueError("task_semantic_invalid: task understanding did not return robot_task")
    return turn.task_intent


def _extract_json(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        if not text.endswith("```"):
            raise QwenProviderError("unterminated JSON fence", code="model_output_not_json")
        text = text[3:].strip()
        if text.startswith("json"):
            text = text[4:].lstrip()
        text = text[:-3].rstrip()
    decoder = json.JSONDecoder()
    try:
        value, end = decoder.raw_decode(text)
    except json.JSONDecodeError as exc:
        raise QwenProviderError(f"model output is not JSON: {exc.msg}", code="model_output_not_json") from exc
    if not isinstance(value, dict) or text[end:].strip():
        raise QwenProviderError("model output must be exactly one JSON object", code="model_output_not_json")
    return value
