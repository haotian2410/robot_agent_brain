"""Recovery of a technical interruption. Business semantics still belong to C+D/U.

A retry ticket identifies a single non-mutating failed request by task id.
No old scene, visual id, authority, preset or command file is restored.
"""

from __future__ import annotations

import re

from ..reliability import current
from ..session.fusion_memory import is_cancel
from . import replies
from .protocol import digest


def control(text):
    """Only complete, explicit session controls. Never match inside an instruction."""
    if is_cancel(text):
        return "cancel"
    word = " ".join(text.casefold().strip().rstrip("。.!！?？").split())
    if word in {
        "继续",
        "重试",
        "再试一次",
        "继续上个任务",
        "继续刚才的任务",
        "continue",
        "resume",
        "try again",
        "retry",
    }:
        return "retry"
    if word in {
        "进度",
        "任务进度",
        "查看进度",
        "刚才做到哪里了",
        "任务完成了吗",
        "status",
        "task status",
        "check progress",
        "what's the status",
    }:
        return "status"
    return None


def eligible(payload):
    return (
        isinstance(payload.get("command"), str)
        and bool(payload["command"].strip())
        and not payload.get("quickCommandIds")
        and payload.get("change_kind", "scene_edit") == "scene_edit"
        and not control(payload.get("command", ""))
    )


def ticket(store, session, before):
    with store.lock:
        prev = store.db.execute(
            "SELECT id FROM tasks WHERE session=? AND id<? AND terminal=1 ORDER BY id DESC LIMIT 1",
            (session, before),
        ).fetchone()
    if not prev:
        return None
    record = store.get(prev[0])
    recovery = (record["result"] or {}).get("recovery") or {}
    if not isinstance(recovery, dict) or recovery.get("can_retry") is not True:
        return None
    source = recovery.get("source_task", prev[0])
    if type(source) is not int or not 0 < source < before:
        return None
    if source != prev[0]:
        try:
            record = store.get(source)
        except ValueError as exc:
            if str(exc) == "task_not_found":
                return None
            raise
    payload = record["payload"]
    if (
        record["session"] != session
        or not record["terminal"]
        or not record["result"]
        or not store.intact(record)
        or record["boundary"] != "clean"
        or not eligible(payload)
        or record.get("transaction_id")
        or record.get("control_request_id")
        or record["result"].get("executed")
        or record["result"].get("execution")
        or record["result"].get("commitReceipts")
        or replies.completed(record["result"])
        or replies.uncertain(record["result"])
        or not isinstance(record["result"].get("recovery"), dict)
        or record["result"]["recovery"].get("can_retry") is not True
        or record["result"].get("outcome") != "failed"
    ):
        return None
    return record


def interrupted_source(store, row):
    """A crash during 'status' or 'retry' must not consume the original goal.

    The one-live-request-per-session gate keeps the preceding terminal row
    stable. Re-derive the ticket from it without overwriting the fingerprint.
    """
    payload = row["payload"]
    if (
        payload.get("new_task")
        or payload.get("quickCommandIds")
        or payload.get("change_kind", "scene_edit") != "scene_edit"
        or not isinstance(payload.get("command"), str)
        or control(payload["command"]) not in {"retry", "status"}
    ):
        return None
    previous = ticket(store, row["session"], row["id"])
    if previous and payload.get("sceneDigest") == previous["payload"].get("sceneDigest"):
        return previous["id"]
    return None


def recover(service, row, mode):
    """Return a new, current-frame request, or an immediate read-only response."""
    command = row["payload"]["command"]
    kind = control(command)
    if (
        not kind
        or row["payload"].get("new_task")
        or row["payload"].get("change_kind", "scene_edit") != "scene_edit"
    ):
        return row, None
    lang = row["response_language"]
    prior = ticket(service.tasks, row["session"], row["id"])
    if kind == "retry" and prior:
        original = prior["payload"]
        if mode == "sim_truth" and original.get("sceneDigest") != row["payload"].get("sceneDigest"):
            return row, {
                "outcome": "clarification_required",
                "executed": False,
                "reply": replies.msg(lang, *replies.MESSAGES["stale"]),
                "error": {"code": "context_snapshot_changed"},
                "recovery": {"state": "waiting_user", "can_retry": False},
            }
        # Preserve the submitted fingerprint and use this turn's fresh image.
        return dict(
            row,
            retry_source=prior["id"],
            original_command=command,
            payload=dict(
                row["payload"], command=original["command"], new_task=original.get("new_task", False)
            ),
        ), None
    if kind == "status" and prior:
        return row, {
            "outcome": "answered",
            "executed": False,
            "reply": replies.msg(
                lang,
                "上次任务已暂停。可以回复“继续”或“取消”。",
                "The last task is paused. Reply “continue” or “cancel”.",
            ),
            "recovery": {"state": "retryable", "can_retry": True, "source_task": prior["id"]},
        }
    if kind == "cancel" and prior and mode == "sim_truth" and service.config.context_mode != "v3.1":
        return row, {
            "outcome": "answered",
            "status": "cancel",
            "executed": False,
            "dispatchable": False,
            "recovery": {"state": "cancelled", "can_retry": False},
            "reply": replies.msg(
                lang,
                "已取消暂停的任务，保留已提交的结果。",
                "The paused task was cancelled. Committed changes are preserved.",
            ),
        }
    if mode != "sim_truth" and kind in {"cancel", "status"}:
        if kind == "cancel":
            return row, {
                "outcome": "answered",
                "status": "cancel",
                "executed": False,
                "dispatchable": False,
                "recovery": {"state": "cancelled", "can_retry": False},
                "reply": replies.msg(lang, "已取消未执行的目标。", "The pending plan was cancelled."),
            }
        history = service.tasks.operation_memory(row["session"], row["id"])
        state = "completed"
        text = ("没有待处理的操作计划。", "There is no pending plan.")
        if history:
            state, text = _operation_progress(service, row, mode, history[-1])
        return row, {
            "outcome": "answered",
            "status": "progress",
            "executed": False,
            "dispatchable": False,
            "recovery": {"state": state, "can_retry": False},
            "reply": replies.msg(lang, *text),
        }
    return row, None


def _operation_progress(service, row, mode, turn):
    if turn.get("question"):
        return "waiting_user", ("上次操作还需要补充信息。", "The last request needs clarification.")
    worlds = getattr(service, "worlds", None)
    if worlds and turn.get("world_id") and turn.get("request_id"):
        from ..world.policy import receipt_history

        sid = row["session"]
        wid = worlds.current_world(mode, sid)
        if wid == turn["world_id"]:
            snap = worlds.store.snapshot(wid)
            if not snap["retired"]:
                latest = receipt_history(worlds.store, snap, worlds.robot_id, [turn], limit=None)[0]
                if latest["completed"]:
                    return "control_completed", (
                        "控制端已回报计划内技能执行完成，整体目标尚未验收。",
                        "Control reported all planned skills complete. The overall goal is unverified.",
                    )
                if any(e["event_type"] == "execution_failed" for e in latest.get("control_feedback", ())):
                    return "control_failed", ("控制端报告执行失败，已确认的进度仍保留。", "Control reported failure. Confirmed progress is preserved.")
                if latest.get("control_feedback"):
                    return "control_partial", ("已收到控制端反馈，尚未确认全部步骤完成。", "Control reported progress. Not all steps are confirmed.")
    return "planned_only", ("已生成任务预览，尚未收到执行确认。", "A preview is ready. Execution is unconfirmed.")


def prepare_result(store, row, value, blocked=False):
    """Only the pre-commit part of a failed request may get a retry ticket."""
    attempt = current()
    if not attempt:
        return value
    status = store.status(row["id"])
    state = "completed"
    can_retry = False
    if blocked or replies.uncertain(value):
        state = "reconciling"
    elif value.get("status") == "cancel" or value.get("intent") == "cancel":
        state = "cancelled"
    elif value.get("outcome") in {"failed", "clarification_required"}:
        state = "waiting_user"
        p = row["payload"]
        can_retry = (
            replies.technical(value)
            and status["boundary"] == "clean"
            and not replies.completed(value)
            and not value.get("commitReceipts")
            and not value.get("executed")
            and not value.get("execution")
            and eligible(p)
        )
        if can_retry:
            state = "retryable"
    elif value.get("outcome") == "plan_ready":
        state = "planned_only"
    recovery = {"state": state, "can_retry": can_retry}
    if row.get("retry_source"):
        recovery["source_task"] = row["retry_source"]
        value["_resumed_goal"] = row["payload"]["command"]
    if attempt.events:
        value.setdefault("metrics", {})["reliability"] = list(attempt.events)
    if state == "reconciling" or value.get("status") != "progress" or "recovery" not in value:
        value["recovery"] = recovery
    return replies.render(value, row["response_language"], blocked=blocked)


def interrupted_edit(service, session, row, before):
    """Find a lost local checkpoint from an already submitted scene edit.

    This runs in a bounded read-only job. The request journal is only the
    proposed document. Require the independent gateway receipt *and* later
    the live fenced digest from resolveUncertain before adopting any change.
    """
    tx = row.get("transaction_id")
    if (
        not tx
        or row.get("control_request_id")
        or session.scene is None
        or not re.fullmatch("[a-f0-9]{32}", tx)
    ):
        return None
    platform = session.platform
    journal = platform.journal_record(tx)
    if not journal:
        return None
    request = journal.get("request") or {}
    if (
        request.get("transactionID") != tx
        or request.get("browserID") != platform.browser_id
        or request.get("change_kind") != "scene_edit"
    ):
        raise ValueError("recovery_transaction_mismatch")
    if digest(request.get("scene")) == digest(before):
        return None
    receipt = platform._call(
        "GET", "/queryWorldCommit", params={"transactionID": tx, "browser_id": platform.browser_id}
    ).json()
    if (
        isinstance(receipt, dict)
        and receipt.get("status") == "rejected"
        and receipt.get("transactionID") == tx
        and receipt.get("browserID") == platform.browser_id
    ):
        return None
    candidate = service.validate_scene(request["scene"], session)
    platform._check_receipt(receipt, tx, candidate)
    base = request.get("expected") or {}
    if (
        base.get("scene_id") != before.scene_id
        or base.get("scene_version") != before.scene_version
        or base.get("scene_sub_version") != before.scene_sub_version
        or base.get("sceneDigest") != digest(before)
        or candidate.scene_version != before.scene_version + 1
        or candidate.scene_sub_version != 0
    ):
        raise ValueError("recovery_scene_evidence_conflict")
    session.reference_registry.validate_scene(candidate)
    return session._candidate_manager(candidate)


def adopt_verified_edit(session, manager, task_id):
    """A verified edit cannot restore the interrupted language or robot plan."""
    session._commit_manager(manager, user_edit=True)
    session.platform.scene = manager.scene.model_copy(deep=True)
    session._invalidate_plans()
    known = {o.object_id_in_scene for o in manager.scene.objects}
    old = session.dialogue.last_entity_ids
    if any(key not in known for key in old):
        session.dialogue.incomplete_focus_set = True
        session.dialogue.last_entity_ids = [key for key in old if key in known]
    if session.dialogue.last_entity_id not in known:
        session.dialogue.last_entity_id = None
    # Ask for the remaining work on the next turn. No previous effects are
    # inferred as fresh authorization, including a stale multi-step ledger.
    if session.pending_step_ledger:
        session.pending_conversation_turn_id = f"web-{task_id}"
