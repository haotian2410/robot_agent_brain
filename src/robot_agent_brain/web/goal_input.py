"""Route a user reply against *one* conversation state, before D and any lease.

A return value is either the instruction to process, an immediate web reply, or
None when an unresolved failure owns the turn. Only that last path can run R.
"""
from __future__ import annotations

from ..semantics.spatial_phrases import requests_original_scene
from ..session.conversation_memory import FailureChainState
from ..session.fusion_memory import (
    append_proposal, explicit_new_goal, is_cancel, needs_follow_up,
)


def _english(request):
    return getattr(request, "language", None) in {"en-US", "en"}


def _question(code, text):
    return {"outcome": "clarification_required", "executed": False, "reply": text,
            "clarification_question": text, "error": {"code": code, "message": text}}


def cancel_goal(session, request):
    chain = session.conversation_memory.unresolved_chain
    if chain is not None:
        chain.state = FailureChainState.CANCELLED
        chain.latest_question = None
    session.last_recovery_evidence = None
    session.fusion_context["intent"] = "cancel"
    reply = ("Cancelled the pending goal. Committed changes are preserved." if _english(request)
             else "已取消未完成的目标，保留已提交的结果。")
    return {"outcome": "answered", "executed": False, "error": None, "reply": reply}


def queue_addition(session, request, chain, decision):
    session.conversation_memory.goals.queued_goals.append(decision.instruction)
    session.fusion_context.update(intent="append", queued=True)
    chain.state = FailureChainState.WAITING_USER
    fallback = "Please specify the earlier target." if _english(request) else "请先确认前一步的目标。"
    return _question("context_append_pending", chain.latest_question or fallback)


def restore_selection(session, scene_digest):
    """The blocked step owns the choice, regardless of later messages.

    Require the same catalog and committed scene. A closed answer has no
    standalone instruction to reinterpret if its evidence has expired.
    """
    from ..semantics.recovery_frame import amend_selection
    from ..session.pending_proposal import PendingSelection
    ctx = session.fusion_context
    pipeline = session.pipeline
    turn = amend_selection(session.conversation_memory.active_failure_chain,
        getattr(session, "last_recovery_evidence", None),
        scene_digest=scene_digest,
        catalog_revision=getattr(getattr(pipeline, "asset_catalog", None), "revision", None),
        reference_catalog=getattr(getattr(pipeline, "grounder", None), "scene_reference_catalog", None),
        revision=None if ctx.get("direct_answer") else ctx.get("intent"),
        asset_catalog=getattr(pipeline, "asset_catalog", None),
        aliases=getattr(pipeline, "aliases", None))
    if turn:
        amendment, = session.last_recovery_evidence["accepted_amendments"]
        ctx.update(amended_turn=turn,
                   amendment_scope={k: amendment[k] for k in ("field", "subject_role")},
                   pending_selection=PendingSelection.capture(turn, amendment, scene_digest))
    elif ctx.get("direct_answer"):
        raise ValueError("failure_context_candidate_snapshot_changed")
    return turn


def supersede(session, request, chain):
    chain.state = FailureChainState.SUPERSEDED
    chain.latest_question = None
    session.last_recovery_evidence = None
    session.fusion_context["intent"] = "new_task"
    return request.command


def goal_input(session, request, provider, *, limit=5) -> str | dict | None:
    text = request.command
    ctx = session.fusion_context
    memory = session.conversation_memory
    chain = memory.unresolved_chain
    goals = memory.goals
    if is_cancel(text):
        return cancel_goal(session, request)
    if chain is not None:
        # A live R owns the meaning of the user's answer, including the
        # choice to start over. Do not run a second natural-language router.
        # A closed or partially executed chain is not allowed to call R.
        resumable = (chain.state.value in {"waiting_user", "resolving"}
                     and len(chain.failed_user_turn_ids) < limit
                     and not any(row.confirmed_effects for row in chain.step_ledger))
        if not resumable and explicit_new_goal(text):
            return supersede(session, request, chain)
        return None

    if getattr(request, "new_task", False) or not needs_follow_up(goals, text):
        ctx["intent"] = "new_task"
        return text
    # Only one owner for the meaning of a change. In particular a direction
    # can describe a member, its destination, or which item goes first.
    follow = provider.resolve_follow_up(text, goals.language_goal())
    # Appending reactivates an entire unexecuted proposal. A self-contained
    # command by itself does not grant authority to run that old proposal.
    if follow.intent == "append" and goals.has_proposal and explicit_new_goal(text):
        ctx["intent"] = "new_task"
        return text
    ctx["intent"] = follow.intent
    if follow.action and follow.action != "unchanged":
        ctx["revision_action"] = follow.action
        if follow.verb and follow.verb.casefold() in text.casefold():
            ctx["edits"] = [dict(field="action", value=follow.action,
                                 evidence=dict(source="current_user_text", text=follow.verb))]
    if follow.intent == "follow_up" and goals.lifecycle == "completed":
        ctx["continued_domain"] = goals.completed_domain
    if follow.spacing:
        if not goals.placement or goals.completed_domain != "scene_edit" or goals.lifecycle != "completed":
            raise ValueError("failure_context_candidate_snapshot_changed")
        ctx.update(spacing=follow.spacing, edits=[dict(
            field="distance", subject_role="target", value=follow.spacing.measurement.metres,
            evidence=dict(source="current_user_text", text=text, basis=follow.spacing.basis))])
        return text
    if follow.reselect:
        previous = goals.pending_selection
        if not previous or not goals.has_proposal:
            raise ValueError("failure_context_candidate_snapshot_changed")
        key = previous.criterion
        value = getattr(follow.reselect, key, None)
        if not value:
            raise ValueError("failure_context_candidate_snapshot_changed")
        ctx.update(reselect=follow.reselect, edits=[
            dict(field="selection", subject_role=previous.role,
                 value=value if key == "color" else {"relation": value,
                                                       "reference": "table" if key == "region" else None},
                 evidence=dict(source="current_user_text", text=text))])
        return previous.turn.instruction
    if follow.reuse:
        if not goals.bound_choice or goals.lifecycle != "planned" or goals.pending_questions:
            raise ValueError("failure_context_candidate_snapshot_changed")
        ctx.update(keep_choice=True, edits=[dict(field="keep_choice", subject_role="target",
            value=True, evidence=dict(source="current_user_text", text=text))])
        return follow.instruction
    if follow.permutation:
        if not goals.reorderable or not goals.has_proposal:
            raise ValueError("failure_context_candidate_snapshot_changed")
        ctx.update(ordered_clauses=[goals.remaining[i - 1] for i in follow.permutation],
                   permutation=follow.permutation, edits=[
                       dict(field="order", subject_role="operations", value=follow.permutation)])
        return follow.instruction
    if follow.member_priority:
        group = goals.shared_transfer
        if not group or not goals.has_proposal:
            raise ValueError("failure_context_candidate_snapshot_changed")
        ctx.update(member_priority=follow.member_priority, edits=[
            dict(field="priority", subject_role="source", value=follow.member_priority)])
        return group.turn.instruction
    if follow.intent == "new_task":
        return text
    if follow.intent == "cancel":
        return cancel_goal(session, request)
    if follow.intent == "status":
        if goals.has_proposal:
            reply = "The plan is ready. It has not been executed." if _english(request) else "已生成计划，尚未执行。"
        else:
            reply = "The previous request is complete." if _english(request) else "上一轮请求已完成。"
        return {"outcome": "answered", "executed": False, "error": None, "reply": reply}
    if follow.intent == "ask":
        if goals.has_proposal:
            ctx["proposal_question"] = follow.instruction
        return _question("context_action_ambiguous", follow.instruction)
    if requests_original_scene(follow.instruction) and not requests_original_scene(text):
        raise ValueError("original_scene_requires_explicit_request")
    if follow.intent == "append" and goals.has_proposal:
        return append_proposal(goals.remaining, follow.instruction, english=_english(request))
    return follow.instruction
