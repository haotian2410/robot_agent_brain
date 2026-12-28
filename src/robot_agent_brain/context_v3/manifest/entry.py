"""Single V3.1 decision and routing boundary. No second interpretation on failure."""

from __future__ import annotations

from ...contracts.decomposition import SubtaskKind
from ...models.qwen_http import QwenProviderError
from ...models.task_decomposition import DecompositionClarification
from ...scene.initial_robot import split_initial_robot
from ...semantic_context import ACTIVE
from ...semantics.noun_index import named_assets
from ...web.goal_input import _english, _question, cancel_goal
from ..entry import _blocked, _status
from ..manifest_safety import StepAuthority
from .diff import compile_plan
from .edits import amend_step
from .reader import read
from .runtime import Run, Segment
from .state import RESULT_ROLES, Unresolved
from .view import build


def _classify(program, provider):
    unknown = [p for p in program.actions if not p.route]
    if not unknown:
        return
    try:
        decisions = provider.decide_routes(
            [split_initial_robot(p.instruction)[1] for p in unknown]
        )
    finally:
        calls = getattr(getattr(provider, "fusion_router", None), "calls", None)
        pages = getattr(provider, "last_decomposition_pages", None)
        if pages and calls:
            pages[-1]["decisions"] = list(calls)
    if len(decisions) != len(unknown):
        raise ValueError("router_result_incomplete")
    for i, part in enumerate(unknown):
        part.route = SubtaskKind(decisions[i]).value


def _check_producers(program):
    """Reject impossible result types before any segment can commit.

    JEV has classified the entire list at this boundary. A dependency on a
    particular instance still needs a verified result when the consumer runs.
    """
    prior = {}
    for step in program.actions:
        for role, uid in step.depends_on.items():
            producer = prior.get(uid)
            result = step.origin.result_roles.get(role)
            if producer is None or result not in RESULT_ROLES[producer.route]:
                raise ValueError(
                    f"context_result_role_invalid:{program.assignment(step.key).id}.{role}"
                    f"<-{program.assignment(uid).id if producer else '?'}.{result}"
                )
            program.required_results.setdefault(uid, set()).add(result)
        prior[step.key] = step


def _base_permissions(session, run, p):
    plan = run.program
    prior = plan.prior(p.key)
    change = plan.edits.get(p.key)
    evidence = plan.source(p.key)
    named = set()
    compared = set()
    if change:
        inventory = getattr(session.pipeline, "asset_catalog", None)
        nouns = named_assets(evidence, inventory)
        for role, fields in change.items():
            if (
                prior
                and prior.canonical
                and fields.keys() <= {"selection", "color", "count"}
                and (group := prior.origin.groups.get(role))
                and group.candidate_ids
                and (
                    prior.unresolved == role
                    or role in prior.grants
                    and set(prior.grants[role].ids) == set(group.candidate_ids)
                )
            ):
                from ...contracts.turn import BrainTurn
                from ...semantics.recovery_frame import StepFields
                from ..binding import _roles
                from ..projection import present

                # A candidate set is an upper bound, never a grant to run
                # the original operation on every member. A later correction
                # may address this role even while another role is pending.
                ptr = present(session, run.owner, group.candidate_ids)
                if not ptr:
                    raise ValueError("context_reference_stale")
                if role in p.grants and not set(ptr.ids) <= set(p.grants[role].ids):
                    raise ValueError("context_reference_conflict")
                p.grants[role] = ptr
                frame = StepFields(BrainTurn.model_validate(prior.canonical))
                if len(ptr.ids) == 2 and any(
                    r.scope == "selection"
                    and r.relation == "on"
                    and r.reference == "table"
                    and r.subject in _roles(frame, role)
                    for r in frame.relations
                ):
                    compared.add(role)
            if fields.get("ref") and (ptr := p.grants.get(role)):
                if any(set(ptr.kinds) <= set(group) for group in nouns.values()):
                    named.add(role)
    return dict(
        quote=evidence,
        instruction=p.instruction,
        route=p.route,
        prior_route=prior.route if prior else None,
        changes=change,
        previous=prior.instruction if prior else "",
        named_refs=frozenset(named),
        compared=frozenset(compared),
        has_subject=any(
            role in {"source", "target"} and len(ptr.ids) == 1
            for role, ptr in p.grants.items()
        ),
    )


def _permissions(session, run, p):
    if ACTIVE.get() is not None:
        from ...semantic_planning.revision import permissions
        return permissions(session, run, p)
    return _base_permissions(session, run, p)


def _verify_revision(session, run, part):
    if ACTIVE.get() is not None:
        from ...semantic_planning.inheritance import verify
        return verify(session, run, part)
    return _base_verification(session, run, part)


def _base_verification(session, run, part):
    auth = _permissions(session, run, part)
    run.permissions[part.key] = StepAuthority.authorize(run.owner, part, auth)
    if part.key in run.program.edits:
        frame = ACTIVE.get()
        if frame and frame.choice:
            from ...semantic_planning.choices import revise
            changed_turn = revise(frame, session, part, run.snapshot.state)
        else:
            changed_turn = amend_step(session, part, run.snapshot.state)
        if changed_turn:
            run.audit(part, changed_turn)


def compile_run(session, run, provider, *, direct=False):
    from .tentative import include, overlay

    view, staged = overlay(session, run, _verify_revision)
    frame = ACTIVE.get()
    plan = run.program = (frame.compile(view, run.decision) if frame else compile_plan(view, run.decision))
    include(plan, staged)
    if direct:
        part, = plan.actions
        if part.route or part.instruction != run.snapshot.current or part.depends_on or part.grants:
            raise ValueError("direct_requires_original_clause")
        part.route = SubtaskKind.ROBOT_TASK.value
    else:
        _classify(plan, provider)
    _check_producers(plan)
    if run.snapshot.state.blocked == "conversation_recovery_blocked" and any(
        p.route != "scene_query" for p in plan.actions
    ):
        raise ValueError("conversation_recovery_blocked")
    if run.decision.intent == "follow_up":
        from ..manifest_safety import check_completed_motion

        check_completed_motion(run.snapshot, plan)
    retained = []
    changed = []
    for part in plan.actions:
        old = plan.prior(part.key)
        item = plan.assignment(part.key)
        if old and not item.edit:
            retained.append(part.route)
        else:
            _verify_revision(session, run, part)
            changed.append(part.route)
        run.steps.append(
            dict(
                step=len(run.steps) + 1,
                step_uid=part.key,
                step_revision=part.origin.revision,
                id=item.id,
                source_text=item.quote or part.origin.quote,
                source_span=item.span or part.origin.span,
                instruction=part.instruction,
                origin="pending" if old else "current",
                inherited_from=old.key if old else None,
                route=part.route,
                changes=plan.edits.get(part.key),
                prior_answer_edits=staged.edits.get(part.key) if staged else None,
            )
        )
    if retained and changed:
        from ..manifest_safety import check_retained

        check_retained(
            quote=run.snapshot.current, retained=tuple(retained), current=tuple(changed)
        )
    for part in plan.actions:
        if (
            run.segments
            and part.route == "robot_task"
            and run.segments[-1].step.kind == "robot_task"
        ):
            run.segments[-1].parts.append(part)
        else:
            run.segments.append(Segment([part], index=len(run.segments) + 1, run=run))


def _snapshot_status(memory, snapshot, en):
    """Answer from the checked manifest, never from the presence of a question."""
    state = snapshot.state

    def answer(zh, english):
        return {
            "outcome": "answered",
            "executed": False,
            "error": None,
            "reply": english if en else zh,
        }

    if snapshot.blocked or state.state == "blocked":
        return answer(
            "任务已停止，需核对上次结果才能继续。",
            "The task stopped. Check the last result before continuing.",
        )
    if state.state == "cancelled":
        return answer("未完成的任务已取消。", "The pending task was cancelled.")
    if state.state == "waiting_user" or state.unresolved:
        done = sum(
            len(r.completed) for r in state.revisions if r.goal_id == state.goal_id
        )
        return answer(
            f"任务尚未完成，已确认完成 {done} 步。还需要补充信息或修改指令。",
            f"The task is incomplete. Confirmed steps: {done}. Please clarify or revise the request.",
        )
    if (
        state.state == "planned_only"
        and memory.pending_context
        and (memory.manifest or memory.goals.lifecycle == "planned")
    ):
        return answer(
            "剩余任务已生成计划，机械臂尚未执行这些步骤。",
            "A plan is ready for the remaining steps. No robot motion was executed for those steps.",
        )
    if memory.manifest is None and not memory.goals.has_proposal:
        # Existing records without step-level evidence keep the legacy display.
        return _status(memory, en)
    if state.state == "completed":
        rev = state.revisions[-1] if state.revisions else None
        if rev and rev.completed:
            return answer(
                f"上次任务已确认完成 {len(rev.completed)} 步。",
                f"The last task has {len(rev.completed)} confirmed step{'s' if len(rev.completed) != 1 else ''}.",
            )
        if rev and rev.withdrawn:
            return answer("剩余步骤已撤回。", "The remaining steps were withdrawn.")
    return answer("当前没有可核实的任务结果。", "No task result has been confirmed.")


def prepare(service, session, request):
    ctx = session.fusion_context
    session.last_recovery_evidence = None
    ctx.update(intent="status", cd_requested=True)
    config = service.config
    memory = session.conversation_memory
    fresh = bool(
        getattr(request, "new_task", False) or not config.conversation_recovery_enabled
    )
    snapshot = build(
        session,
        request.sessionID,
        request.command,
        str(request.clientRequestID),
        fresh=fresh,
        limit=config.conversation_recovery_max_failed_user_turns,
        planning_only=getattr(config, "execution_enabled", True) is False,
    )
    frame = ACTIVE.get()
    if frame is not None:
        snapshot = frame.project(snapshot, session, request)
    provider = service.app.provider
    en = _english(request)
    # A failed decode has no decision and confers no permission. Still archive
    # its evidence separately from the last unambiguous target.
    run = ctx["cd"] = Run(
        snapshot, submitted_digest=getattr(request, "sceneDigest", None)
    )
    # Exact conversation controls must still work during a model outage.
    # Never treat a qualifier inside a compound task as a control.
    from ...reliability import current
    from ...web.recovery import control

    if current() and not fresh:
        action = control(request.command)
        if action == "status":
            return _snapshot_status(memory, snapshot, en)
        if action == "cancel" and not snapshot.blocked:
            run.cancelled = True
            return cancel_goal(session, request)
    try:
        if frame is not None:
            trial = frame.attempt(service, session, request, snapshot)
            if trial is not None:
                ctx["cd"] = trial
                return trial.segments[0].step.instruction
        elif getattr(config, "direct_router_weights", None) or getattr(config, "light_weights", None):
            from .direct import attempt
            trial = attempt(service, session, request, snapshot)
            if trial is not None:
                ctx["cd"] = trial
                return trial.segments[0].step.instruction
        run.decision = decision = frame.read(provider, snapshot) if frame else read(provider, snapshot)
        if decision.intent == "status":
            return _snapshot_status(memory, snapshot, en)
        if decision.intent == "cancel":
            run.cancelled = True
            return cancel_goal(session, request)
        if decision.intent == "clarify":
            from .tentative import remember

            run.unresolved = Unresolved(
                turn=snapshot.turn,
                text=snapshot.current,
                reason="context_needs_clarification",
                question=decision.question,
                candidate=decision.model_dump() if decision.steps else None,
            )
            remember(session, run)
            ctx.update(intent="ask", proposal_question=decision.question)
            return _question("context_needs_clarification", decision.question)
        compile_run(session, run, provider)
    except (QwenProviderError, DecompositionClarification, ValueError) as exc:
        code = (
            str(exc)
            if isinstance(exc, ValueError)
            else getattr(exc, "code", "decomposition_ambiguous")
        )
        run.unresolved = Unresolved(
            turn=snapshot.turn,
            text=snapshot.current,
            reason=code[:160],
            # A failed local patch cannot introduce a second task. A failed
            # new goal can, so a bare supplement must not select one by luck.
            conflicting=bool(snapshot.pending)
            and not (
                run.decision.intent == "update"
                and not run.decision.removed
                and run.decision.steps
                and all(i.id in snapshot.by_alias for i in run.decision.steps)
                and not (
                    snapshot.state.unresolved and snapshot.state.unresolved.conflicting
                )
            ),
            candidate=run.decision.model_dump() if run.decision.steps else None,
        )
        if isinstance(exc, DecompositionClarification):
            return _question("decomposition_ambiguous", str(exc))
        reason = code.split(":")[0]
        # Never grant an effect to a rejected amendment. Give the next
        # turn a specific way to resolve the last verified missing operand.
        if frame and frame.details.get("pending_reason") == "scene_edit_on_reference_not_support":
            if reason == "context_source_incomplete":
                return _question(
                    reason,
                    "I could not retain all the new conditions. The previous support surface was unverified. Please specify the object and another support surface, or cancel."
                    if en else "这次没能完整保留你的补充条件。上次的支撑面仍无法确认，请重新说明物体和可放置的支撑面，或取消任务。",
                )
            if (
                not run.unresolved.conflicting and run.decision.intent == "update"
                and len(run.decision.steps) == 1 and "reference" in run.decision.steps[0].edit
                and reason in {"context_action_ambiguous", "context_change_evidence_missing"}
            ):
                return _question(
                    "scene_edit_on_reference_not_support",
                    "I still can't verify the support surface. Please choose a different surface, such as the table, or cancel this task."
                    if en else "还不能确认这个位置能支撑物体。请改用桌面等可确认的支撑面，或取消这项任务。",
                )
        if (
            reason == "context_change_evidence_missing"
            and run.decision.intent == "update"
            and not run.unresolved.conflicting
            and any(
                (role := snapshot.by_alias[row.id].unresolved)
                and role in row.edit
                and "selection" in row.edit[role]
                for row in run.decision.steps
            )
        ):
            # A reply still leaves the same choice open. Do not guess an
            # extremum or turn the original ambiguity into a system error.
            # Keep the underlying failed evidence check in the turn ledger.
            reason = "context_candidates_not_selected"
        if reason in {
            "context_goal_ambiguous",
            "context_candidates_not_selected",
            "context_step_dependency_invalid",
            "context_reference_stale",
            "context_member_tie",
            "context_committed_distance_unclear",
            "execution_partial_requires_new_task",
            "failure_context_candidate_snapshot_changed",
        }:
            texts = {
                "context_goal_ambiguous": (
                    "Which pending task do you mean? Please restate it.",
                    "还有一条未能解析的指令，请明确你要继续哪个任务。",
                ),
                "context_candidates_not_selected": (
                    "Which of the candidate objects should I use?",
                    "候选物体还未选定，请说明要操作其中哪一个。",
                ),
                "context_step_dependency_invalid": (
                    "Which result does this step need first?",
                    "这一步引用的结果还不可用，请确认依赖的步骤和先后顺序。",
                ),
            }
            if reason in texts:
                return _question(reason, texts[reason][0 if en else 1])
            return _blocked(reason, en)
        if isinstance(exc, ValueError) and reason.startswith(
            ("context_", "router_", "dialogue_", "failure_context_")
        ):
            # Invalid structure, missing authority and provider failures are
            # not evidence of an ambiguous user instruction.
            return {
                "outcome": "failed",
                "executed": False,
                "error": {
                    "code": reason,
                    "message": (
                        "I couldn't validate this task plan. No steps were run."
                        if en
                        else "任务清单未通过校验，本轮未执行。"
                    ),
                },
            }
        raise
    return " → ".join(s.step.instruction for s in run.segments)


def activate(session):
    ctx = session.fusion_context
    run = ctx["cd"]
    steps = run.activate(session)
    # Backward-compatible display projection; never a second source of work.
    ctx.update(
        intent="revise" if run.decision.intent == "update" else "new_task",
        resume=run.decision.intent == "update",
    )
    ctx["edits"] = [
        dict(
            step_uid=uid,
            field=k,
            subject_role=r,
            value=v,
            evidence={"source": "current_user_text", "text": run.program.source(uid)},
        )
        for uid, fields in run.program.edits.items()
        for r, delta in fields.items()
        for k, v in delta.items()
    ]
    return steps
