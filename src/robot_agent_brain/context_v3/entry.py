"""Single web/batch entry point for the V3 context decision."""

from __future__ import annotations

from ..models.task_decomposition import DecompositionClarification
from ..web.goal_input import _english, _question, cancel_goal
from .projection import build
from .reader import read
from .scheduler import Run, compile_run


def _status(memory, en):
    """Answer from committed turns, not an LLM prediction or a reply cache."""
    last = next(
        (
            t
            for t in reversed(memory.recent_turns)
            if not any(r.turn == t.turn_id and r.intent == "status" for r in memory.goals.revisions)
        ),
        None,
    )
    if memory.goals.lifecycle == "cancelled":
        msg = ("The pending task was cancelled.", "未完成的任务已取消。")
    elif memory.unresolved_chain:
        ledger = memory.unresolved_chain.step_ledger
        n = sum(1 for row in ledger if row.completed_outcome)
        msg = (f"The task stopped. Confirmed steps: {n}.", f"任务已暂停，已确认完成 {n} 步。")
    elif memory.goals.has_proposal or last and last.final_outcome == "plan_ready":
        msg = ("A plan was generated. No robot motion was executed.", "已生成计划，机械臂尚未执行。")
    elif last and last.executed:
        msg = ("The simulator confirmed execution.", "仿真已确认执行。")
    elif last and last.final_outcome == "scene_updated":
        msg = ("The scene update was committed.", "场景修改已提交。")
    elif last and last.final_outcome == "answered":
        msg = ("The query was answered.", "查询已完成。")
    elif last:
        msg = ("The task is incomplete.", "任务尚未完成。")
    else:
        msg = ("No previous task is recorded.", "当前没有历史任务记录。")
    return {"outcome": "answered", "executed": False, "error": None, "reply": msg[0 if en else 1]}


def _blocked(reason, en):
    messages = {
        "context_write_not_authorized": (
            "What change would you like me to make? Please name the action and its target.",
            "你希望怎样修改场景？请说明动作和要处理的对象。",
        ),
        "context_operand_evidence_lost": (
            "The objects in this request conflict with the previous goal. Please specify the new objects.",
            "这次提到的对象和上次目标有冲突，请确认本次要操作的对象和目标。",
        ),
        "context_completed_replay": (
            "That step was already completed. Which object or destination do you want to change?",
            "这一步已经完成。请说明这次要改的物体或目的地。",
        ),
        "context_committed_distance_unclear": (
            "The previous move was committed. Do you mean a total distance or another move?",
            "上次移动已提交。这次的距离是指从原位置算起的总距离，还是从当前位置再移动的距离？",
        ),
        "conversation_recovery_exhausted": (
            "Please restate the full task.",
            "已达到补充轮次上限，请重新说明完整任务。",
        ),
        "execution_partial_requires_new_task": (
            "Specify only the unfinished actions.",
            "已有部分命令执行，请明确说明尚未完成的动作。",
        ),
        "context_member_tie": ("Several items tie. Which one?", "有多个对象符合条件，请确认具体对象。"),
        "context_reference_stale": (
            "That reference is no longer current. Which object?",
            "先前引用已失效，请明确当前对象。",
        ),
        "failure_context_candidate_snapshot_changed": (
            "The scene has changed. Please confirm the task again.",
            "候选对象或场景已改变，请重新确认任务。",
        ),
    }
    text = messages.get(
        reason,
        ("Please specify the complete task or the missing argument.", "请说明完整任务或待补充的具体条件。"),
    )[0 if en else 1]
    return _question(reason, text)


def prepare(service, session, request):
    """May answer without a lease. No mutable scene authority is acquired here."""
    ctx = session.fusion_context
    session.last_recovery_evidence = None
    memory = session.conversation_memory
    config = service.config
    fresh = bool(getattr(request, "new_task", False) or not config.conversation_recovery_enabled)
    ctx.update(intent="status", cd_requested=True)
    previous = build(
        session,
        request.sessionID,
        request.command,
        fresh=fresh,
        limit=config.conversation_recovery_max_failed_user_turns,
    )
    en = _english(request)
    # An unparseable response or failed lease must not overwrite the last
    # safely resumable task. Only activation may supersede the old ledger.
    provider = service.app.provider
    decision = read(provider, previous)
    run = ctx["cd"] = Run(
        request.sessionID, previous, decision, submitted_digest=getattr(request, "sceneDigest", None)
    )
    what = decision.intent
    if what == "status":
        return _status(memory, en)
    if what == "cancel":
        memory.pending_context.clear()
        return cancel_goal(session, request)
    if previous.blocked and what not in {"new_task", "follow_up"}:
        return _blocked(previous.blocked, en)
    if what == "clarify":
        ctx["intent"] = "ask"
        if memory.goals.has_proposal and not memory.unresolved_chain:
            ctx["proposal_question"] = decision.question
        return _question("context_needs_clarification", decision.question)
    try:
        compile_run(session, run, provider, can_execute=config.execution_enabled)
    except DecompositionClarification as exc:
        return _question("decomposition_ambiguous", str(exc))
    except ValueError as exc:
        code = str(exc)
        if code.startswith(("context_", "failure_context_", "router_")):
            return _blocked(code, en)
        raise
    if decision.change:
        key = decision.change.field
        role, _, field = key.rpartition(".")
        # The decision is immutable (tuples), the durable revision uses
        # JSON values. A tuple in the open-ended goal journal would reload
        # as a list and make the session store reject a valid permutation.
        value = decision.change.model_dump(mode="json")["value"]
        ctx["edits"] = [
            {
                "field": field,
                "subject_role": role or "task",
                "value": value,
                "evidence": {"source": "current_user_text", "text": decision.change.quote},
            }
        ]
        if field == "member_first":
            ctx["member_priority"] = decision.change.value
    return (
        run.segments[0].step.instruction
        if len(run.segments) == 1
        else " → ".join(s.step.instruction for s in run.segments)
    )


def activate(session):
    ctx = session.fusion_context
    run = ctx["cd"]
    steps = run.activate(session)
    what = run.decision.intent
    ctx.update(intent={"continue": "refine"}.get(what, what), resume=what in {"continue", "revise", "append"})
    return steps
