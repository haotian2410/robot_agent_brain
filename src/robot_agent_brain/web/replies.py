"""One public vocabulary for submission, polling, conversation and recovery.

Exception text and model payloads are evidence, not localized UI strings.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path

from pydantic import ValidationError

LOG = logging.getLogger(__name__)
_MACHINE = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,95}")
_UNSAFE = re.compile(
    r"Traceback|[A-Za-z]+(?:Error|Exception)\b|validation error|Pydantic|input_value="
    r"|(?:^|\W)[a-zA-Z]\w*_\w+|https?://|/(?:home|tmp|var|usr|opt)/|[A-Z]:\\"
    r"|(?:api[_ -]?key|authorization|bearer)\s*[:= ]|诊断 task-|[（(][A-Z]{4,}[）)]",
    re.IGNORECASE,
)


def msg(locale, zh, en):
    return en if locale == "en-US" else zh


def safe_text(text):
    return isinstance(text, str) and text.strip() and not _UNSAFE.search(text)


def machine_code(raw, default="brain_internal_failure"):
    if isinstance(raw, str) and _MACHINE.fullmatch(raw):
        return raw
    return default


def exception_code(exc):
    if isinstance(exc, (sqlite3.Error, OSError)):
        return "service_storage_unavailable"
    if isinstance(exc, ValidationError):
        return "invalid_request"
    if isinstance(exc, (ValueError, LookupError)):
        return machine_code(str(exc).split(":", 1)[0], "invalid_request")
    return "brain_internal_failure"


def diagnose(root, identifier, stage, exc):
    """A full disk, broken stderr or log failure cannot change a task outcome."""
    if not root:
        return
    try:
        # Do not log arbitrary request content, model bodies or auth headers.
        import traceback

        from .gateway import durable_json

        frames = traceback.extract_tb(exc.__traceback__, limit=12)
        durable_json(
            Path(root) / "_diagnostics" / str(identifier) / f"{stage}.json",
            {
                "task_id": identifier,
                "stage": stage,
                "exception": type(exc).__name__,
                "code": exception_code(exc),
                "frames": [{"file": Path(f.filename).name, "line": f.lineno, "call": f.name} for f in frames],
            },
        )
    except Exception:
        try:
            LOG.warning("diagnostic unavailable for %s (%s)", identifier, stage)
        except Exception:
            pass


MESSAGES = {
    "quick_format": (
        "这条快捷指令与当前任务接口不兼容，本次未下发。请换一条快捷指令，或直接输入任务。",
        "This preset is incompatible with the current task interface. Nothing was sent. Choose another preset or type the task.",
    ),
    "quick_scene": (
        "快捷指令与当前场景或设备不匹配，本次未下发。请重新加载对应的预设场景，或直接输入任务。",
        "This preset does not match the current scene or hardware. Nothing was sent. Reload the matching scene or type the task.",
    ),
    "quick_sequence": (
        "所选快捷指令与当前持物状态或动作顺序冲突，本次未下发。请核对夹爪状态或分开选择。",
        "The preset conflicts with the current grasp or action order. Nothing was sent. Check the gripper or choose separate tasks.",
    ),
    "upload": (
        "接收请求超时，任务尚未创建。请检查连接后重新发送。",
        "The request timed out before it was accepted. Check the connection and resend it.",
    ),
    "retired": (
        "此会话已停止使用，历史记录仍保留。请新建会话继续。",
        "This session has been retired. Its history is preserved. Start a new session to continue.",
    ),
    "busy": (
        "上一个任务还在处理，请等它结束后再发送。",
        "A task is still running. Please wait until it finishes.",
    ),
    "queue": ("当前排队任务较多，请稍后再试。", "The task queue is busy. Please try again shortly."),
    "invalid": (
        "请求信息不完整或格式有误，请检查输入或重新载入当前会话。",
        "The request is incomplete or invalid. Check the input or reload this session.",
    ),
    "mode": (
        "输入与当前会话模式不符。切换模式请新建会话。",
        "This request does not match the session mode. Start a new session to switch modes.",
    ),
    "conflict": (
        "这次请求的内容与已收到的请求不同，请先查看上一条结果。",
        "This request differs from one already received. Check the previous result first.",
    ),
    "binding": (
        "会话与当前页面不匹配，请重新打开对应会话。",
        "Reopen this session in the browser that owns it.",
    ),
    "unknown": (
        "上一次操作的现场或执行结果仍待核验。为避免重复操作，已暂停修改，请先核对现场。",
        "The scene or previous execution is unconfirmed. Verify the current state before making more changes.",
    ),
    "stale": (
        "现场已经变化，请重新载入当前场景，再确认要操作的对象。",
        "The scene has changed. Reload it and confirm which object to use.",
    ),
    "missing": (
        "当前场景中找不到符合条件的对象。请换一个对象，或补充名称和位置。",
        "No matching object was found. Choose another object or specify its name and location.",
    ),
    "unsupported": (
        "当前平台或对象不支持这项操作。可以换一个目标或改用支持的操作。",
        "This platform or object does not support the requested action. Choose another target or action.",
    ),
    "space": (
        "这个位置未通过空间检查，请调整位置、间距或数量。",
        "The placement did not pass the space checks. Try another location, spacing or quantity.",
    ),
    "image": (
        "没有取得可用的相机画面。请检查相机或补充当前照片后再试。",
        "No usable image is available. Check the camera or supply a current photo.",
    ),
    "withdrawal_scope": (
        "未取消待办。若要放弃全部未完成的步骤，请回复“取消”。若只需取消一部分，请说明要保留哪些步骤。",
        "The pending steps are unchanged. Reply “cancel” to drop them all, or specify which steps to keep.",
    ),
    "intent": (
        "还不能确认要执行的动作和目标。请说明要操作哪个对象，以及希望怎样处理。",
        "I could not confirm the action and target. Which object should I use, and what should I do with it?",
    ),
    "reference": (
        "还不能确定指的是哪个对象，请补充名称、颜色或位置。",
        "Which object do you mean? Please specify its name, color or position.",
    ),
    "planning": ("本轮未能生成可靠的计划。", "I could not produce a reliable plan this time."),
    "offline": ("规划服务暂时不可用。", "The planning service is temporarily unavailable."),
    "model_busy": (
        "规划服务的可用容量暂时不足，请稍后再试。",
        "The planner is temporarily at capacity. Please try again shortly.",
    ),
    "input_limit": (
        "本轮规划所需的信息量超过模型容量。请缩小任务范围或分开说明。",
        "This request exceeds the planner's input capacity. Please narrow the task or split it into parts.",
    ),
    "timeout": ("等待处理结果超时。", "The request timed out."),
    "restart": ("服务重启时这个任务尚未完成。", "The service restarted while processing this task."),
    "storage": (
        "任务记录暂时无法读写，请稍后查看任务状态。",
        "Task storage is temporarily unavailable. Check the task status shortly.",
    ),
    "system": ("这次处理遇到异常。", "Processing was interrupted."),
    "missing_record": (
        "未找到对应的任务或会话，请核对后再试。",
        "This task or session could not be found. Check the selection and try again.",
    ),
    "controller": (
        "本次操作未能完成，请先核对执行结果。",
        "The operation did not finish. Check the execution result before continuing.",
    ),
}
TAGS = {
    # Only deterministic, pre-dispatch preset checks can assert no execution.
    **dict.fromkeys((
        "quick_command_unsupported", "quick_empty_task", "quick_template_invalid",
        "quick_file_missing", "quick_local_ols_required", "quick_file_invalid",
        "quick_path_invalid", "quick_duplicate_key", "quick_invalid_dependency",
        "quick_arm_invalid", "quick_pickup_reference_invalid", "quick_same_source_and_destination",
    ), "quick_format"),
    **dict.fromkeys((
        "quick_dual_assembly_unsupported", "quick_options_changed", "quick_object_mismatch",
        "quick_platform_mismatch", "quick_platform_unsupported", "quick_preset_scene_required",
        "quick_scene_changed", "quick_scene_mismatch", "quick_unknown_id",
    ), "quick_scene"),
    **dict.fromkeys((
        "quick_gripper_empty", "quick_gripper_occupied", "quick_pour_holding_mismatch",
    ), "quick_sequence"),
    "request_timeout": "upload",
    "task_payload_invalid": "invalid",
    "session_retired": "retired",
    "task_busy": "busy",
    "queue_full": "queue",
    "session_not_found": "missing_record",
    "task_not_found": "missing_record",
    "artifact_not_found": "missing_record",
    "idempotency_conflict": "conflict",
    "session_browser_not_active": "binding",
    "invalid_request": "invalid",
    "session_context_required": "invalid",
    "service_restarted": "restart",
    "service_storage_unavailable": "storage",
    "router_unavailable": "offline",
    "model_unavailable": "offline",
    "model_capacity": "model_busy",
    "model_input_limit": "input_limit",
    "provider_error": "planning",
    "context_schema_invalid": "planning",
    "model_envelope_invalid": "planning",
    "task_result_missing": "system",
    "gateway_transport_error": "offline",
    "router_ambiguous": "intent",
    "router_action_missing": "intent",
    "router_read_conflict": "intent",
    "router_motion_conflict": "intent",
    "semantic_protocol_error": "intent",
    "gateway_lease_not_granted": "binding",
    "gateway_commit_rejected": "stale",
    "gateway_commit_unknown": "unknown",
    "gateway_commit_readback_mismatch": "unknown",
    "gateway_commit_receipt_invalid": "unknown",
    "gateway_lease_invalid": "unknown",
    "visual_planning_failed": "planning",
    "context_write_not_authorized": "intent",
    "context_cancel_scope_invalid": "withdrawal_scope",
    "conversation_recovery_pending_ledger": "unknown",
    "conversation_recovery_blocked": "unknown",
    "gateway_unlock_unconfirmed": "unknown",
    "checkpoint_write_failed": "storage",
    "context_snapshot_changed": "stale",
    "execution_partial_requires_new_task": "unknown",
    "worker_failed": "system",
    "brain_internal_failure": "system",
    "conversation_checkpoint_interrupted": "stale",
}
TECHNICAL = frozenset({"timeout", "restart", "planning", "system", "offline", "storage", "model_busy"})


def category(code):
    code = code.lower()
    if code in TAGS:
        return TAGS[code]
    for tag, fragments in (
        ("unknown", ("reconciliation", "lease_uncertain", "effect_unknown")),
        ("mode", ("runtime_",)),
        ("timeout", ("timeout", "deadline")),
        ("image", ("camera", "image", "frame_", "photo_")),
        ("stale", ("digest", "stale", "scene_conflict", "browser_scene", "scene_version")),
        ("reference", ("ambigu", "reference", "selection", "candidates_not_selected", "unbound")),
        ("missing", ("grounding_missing", "asset_not_found", "object_not_found")),
        ("unsupported", ("unsupported", "not_supported", "capability_", "unregistered")),
        ("space", ("collision", "overlap", "out_of_bounds", "capacity", "workspace_bounds")),
        ("planning", ("provider", "schema", "truncated", "planner", "model_output", "protocol", "router_")),
        ("intent", ("context_", "unconfirmed_", "motion_", "dialogue_", "decomposition_")),
    ):
        if any(t in code for t in fragments):
            return tag
    return "system"


def submit_error(code, locale, status):
    tag = category(code)
    if tag == "system" and status < 500:
        tag = "invalid"
    return {"code": code, "message": msg(locale, *MESSAGES[tag])}


def uncertain(value):
    recovery = value.get("recovery_context") if isinstance(value.get("recovery_context"), Mapping) else {}
    execution = value.get("execution") if isinstance(value.get("execution"), Mapping) else {}
    return bool(
        recovery.get("lease_state") in ("unknown", "quarantine")
        or value.get("execution_status") == "unknown"
        or value.get("scene_commit_status") == "unknown"
        or execution.get("effect") == "unknown"
    )


def completed(value):
    metrics = value.get("metrics")
    steps = metrics.get("steps") if isinstance(metrics, Mapping) else None
    return (
        sum(1 for step in steps if isinstance(step, Mapping) and step.get("state") == "completed")
        if isinstance(steps, list)
        else 0
    )


def technical(value):
    err = value.get("error") or {}
    if not isinstance(err, Mapping) or not machine_code(err.get("code"), ""):
        return False
    code = machine_code(err.get("code"))
    tag = category(code)
    return (
        value.get("outcome") == "failed"
        and not value.get("execution")
        and tag in TECHNICAL
        and (tag != "system" or code in TAGS)
    )


def render(value, locale, *, blocked=False):
    """Render a public copy. Stored legacy envelopes are never rewritten on read."""
    data = dict(value, response_language=locale)
    outcome = data.get("outcome")
    error = data.get("error") or {}
    if not isinstance(data.get("error"), Mapping) and data.get("error") is not None:
        data.pop("error")
    error = error if isinstance(error, Mapping) else {}
    # A model may decline a request without emitting an exception envelope.
    # Preserve that outcome across both the worker and polling render passes.
    declined = data.get("turn_status") == "unsupported_task" and data.get("turn_kind") == "unsupported_task"
    code = machine_code(error.get("code"), "unsupported_task" if declined else "brain_internal_failure")
    tag = category(code)
    question = data.get("clarification_question") or data.get("question") or data.get("reply")
    text = data.get("reply")
    waiting = outcome == "clarification_required"
    recovery = data.get("recovery") if isinstance(data.get("recovery"), Mapping) else {}
    if blocked or uncertain(data) or recovery.get("state") == "reconciling":
        tag = "unknown"
        text = msg(locale, *MESSAGES[tag])
    elif waiting:
        text = (
            question
            if safe_text(question) and (locale == "zh-CN") == bool(re.search("[一-龥]", question))
            else msg(locale, *MESSAGES["reference" if tag == "reference" else "intent"])
        )
    elif outcome == "failed":
        if data.get("execution") and tag != "unknown":
            tag = "controller"
        text = msg(locale, *MESSAGES[tag])
        if (declined and code == "unsupported_task" and tag == "unsupported"
                and safe_text(data.get("clarification_question"))
                and (locale == "zh-CN") == bool(re.search("[一-龥]", question))):
            text = question
        if recovery.get("can_retry") and tag != "unknown":
            text += msg(
                locale,
                "任务已保留，可以回复“继续”或“取消”。",
                " The task is saved. Reply “continue” or “cancel”.",
            )
        elif tag in TECHNICAL:
            text += msg(
                locale, "请核对进度后说明还需完成的操作。", " Check progress and specify the remaining work."
            )
    elif not safe_text(text):
        text = msg(
            locale,
            *{
                "scene_updated": ("场景已更新。", "The scene was updated."),
                "robot_configured": ("机械臂设置已更新。", "The robot settings were updated."),
                "plan_ready": ("计划已生成，尚未执行。", "The plan is ready. It has not been executed."),
            }.get(outcome, ("请求已处理。", "The request was processed.")),
        )
    if outcome in {"failed", "clarification_required"}:
        count = completed(data)
        prefix = ""
        if count:
            prefix = msg(
                locale, f"已完成 {count} 步。", f"{count} step{'s' if count != 1 else ''} completed. "
            )
        elif isinstance(data.get("commitReceipts"), list) and any(
            item.get("status") == "committed" for item in data["commitReceipts"] if isinstance(item, Mapping)
        ):
            prefix = msg(locale, "已有场景更改提交。", "Scene changes were committed. ")
        if not text.startswith(prefix):
            text = prefix + text
    data["reply"] = text
    if waiting or data.get("clarification_question"):
        data["clarification_question"] = text
    if data.get("question"):
        data["question"] = text
    if error or outcome == "failed":
        details = dict(error.get("details") or {}) if isinstance(error.get("details"), Mapping) else {}
        for key in ("reason", "gateway_error_code", "operation", "geometry_source"):
            if key in details and not machine_code(details[key], ""):
                details.pop(key)
        data["error"] = {
            "code": code,
            "message": text,
            **{k: error[k] for k in ("category", "stage") if k in error},
            "details": {
                k: v
                for k, v in details.items()
                if k
                in {
                    "diagnostic_id",
                    "candidate_ids",
                    "http_status",
                    "gateway_error_code",
                    "reason",
                    "candidate_attempts",
                    "spacing_factor",
                    "search_exhaustive",
                    "pattern",
                    "operation",
                    "requested_count",
                    "clearance_m",
                    "margin_m",
                    "region_min",
                    "region_max",
                    "footprint_min",
                    "footprint_max",
                    "dimensions_m",
                    "object_id",
                    "conflict_object_ids",
                    "geometry_source",
                }
            },
        }
    return data


_INTERNAL = frozenset(
    {
        "traceback",
        "stacktrace",
        "stderr",
        "stdout",
        "diagnostic_message",
        "exception",
        "response_body",
        "api_key",
        "authorization",
        "raw_response",
    }
)
_TEXT_FIELDS = frozenset(
    {
        "message",
        "reply",
        "reason",
        "question",
        "error",
        "clarification_question",
        "description",
        "error_message",
        "diagnostic",
        "detail",
        "failureReason",
    }
)


def public_view(value):
    """Filter nested legacy step failures on the wire, preserving stored receipts.

    Machine identifiers, coordinates, and user object names have their own
    contracts. Never redact a whole protocol object because it has underscores.
    """
    if isinstance(value, list):
        return [public_view(item) for item in value]
    if not isinstance(value, Mapping):
        return value
    data = {}
    for key, child in value.items():
        if key.startswith("_") or key.lower() in _INTERNAL:
            continue
        if isinstance(child, str):
            if key in _TEXT_FIELDS and not safe_text(child) and not machine_code(child, ""):
                continue
            if key in {"diagnostic_id", "stage", "category", "code"} and not machine_code(child, ""):
                continue
        data[key] = public_view(child)
    return data
