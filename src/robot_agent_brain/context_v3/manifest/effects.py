"""Join semantic steps, typed operations and receipts without inferring a one-to-one cardinality."""

from __future__ import annotations

from ...semantics.recovery_frame import StepFields
from ...web.protocol import digest
from ..contracts import RoleSet, StepRecord, TurnFact
from ..journal import COMMITTED, _operations
from ..projection import present
from .members import record_groups
from .state import creates_members, identity


def _mapping(segment, result):
    """Join via IDs assigned by U and the expander, not lengths or suffixes."""
    lineage = segment.lineage
    trace = (result.planner_trace or {}).get("skill_plan_validation", {})
    mapping = trace.get("command_operation_map", [])
    origins = result.expansion_origins
    expanded = {}
    bindings = {}
    for op in result.grounded_task.operations:
        key = op.operation_id
        base = origins.get("operations", {}).get(key, key)
        if base not in lineage or key in expanded:
            raise ValueError("context_operation_origin_invalid")
        expanded[key] = lineage[base]
    for entity in result.grounded_task.entities:
        base = origins.get("entities", {}).get(entity.entity_id, entity.entity_id)
        bindings.setdefault(base, []).extend(entity.scene_object_ids)
    ids = [str(c.command_id) for c in result.commands.commands]
    indexed = {}
    for row in mapping:
        cid = str(row["command_id"])
        op = row["operation_id"]
        if cid in indexed or op not in expanded:
            raise ValueError("context_command_origin_invalid")
        indexed[cid] = op
    if set(ids) != set(indexed) or len(set(ids)) != len(ids):
        raise ValueError("context_command_origin_invalid")
    segment.bindings = bindings
    segment.observed = {
        "request_id": result.commands.request_id,
        "operations": expanded,
        "commands": {key: indexed[key] for key in ids},
    }


def capture(run, session, result):
    """Invoked inside the existing planning boundary, before dispatch."""
    if result.status != "accepted" or not session.scene:
        return
    s = run.current
    if result.grounded_task:
        _mapping(s, result)
        for p in s.parts:
            local = s.names[p.key]
            p.bindings = {
                key: list(s.bindings[sym])
                for key, sym in local.items()
                if sym in s.bindings
            }
            turn = s.units[p.key]
            frame = StepFields(turn)
            p.roles = {}
            for role in ("source", "target", "destination", "reference"):
                ptr = present(
                    session,
                    run.owner,
                    [
                        n
                        for op in frame.operations
                        for n in p.bindings.get(getattr(op, role), ())
                    ],
                )
                if ptr:
                    p.roles[role] = ptr
            focus = p.roles.get("source") or p.roles.get("target")
            if focus:
                p.roles["focus"] = focus
            record_groups(p, turn)
        return
    (p,) = s.parts
    if result.scene_patch:
        # Deletions deliberately have no live role. Preserve the affected
        # IDs for audit without reissuing them as usable handles.
        s.affected_ids = list(
            dict.fromkeys(op.object_id_in_scene for op in result.scene_patch.operations)
        )
        s.removed_ids = list(result.deleted_object_ids)
    focus = present(
        session,
        run.owner,
        result.focus_object_ids
        or (result.scene_query_result.object_ids if result.scene_query_result else ()),
    )
    p.bindings = {k: list(v) for k, v in result.edit_bindings.items()}
    s.bindings = p.bindings
    if focus:
        p.roles["focus"] = p.roles[
            "members" if s.turn.arrangement_spec else "target"
        ] = focus
        if creates_members(s.turn):
            created = present(
                session, run.owner, [n for n in focus.ids if n not in s.before]
            )
            if created:
                p.roles["created_set"] = created
    if s.turn.scene_edit:
        reference = present(
            session,
            run.owner,
            [
                n
                for op in s.turn.scene_edit.operations
                for n in p.bindings.get(op.reference, ())
            ],
        )
        if reference:
            p.roles["reference"] = reference
    s.roles = dict(p.roles)


def _commands(execution, ids):
    success = {
        str(key)
        for row in execution.get("operation_results", [])
        for key in row.get("completed_command_ids", ())
    }
    skipped = {str(key) for key in execution.get("not_run_command_ids", ())}
    failed = set()
    for item in execution.get("steps") or ():
        if item.get("command_id") is None:
            continue
        key = str(item["command_id"])
        if item.get("status") == "success":
            success.add(key)
        elif item.get("status") == "failed":
            failed.add(key)
        elif item.get("status") == "not_run":
            skipped.add(key)
    if (success & (skipped | failed)) or (skipped & failed):
        raise ValueError("context_receipt_conflict")
    return {
        k: "success"
        if k in success
        else "failed"
        if k in failed
        else "not_run"
        if k in skipped
        else "unconfirmed"
        if execution
        else "planned"
        for k in ids
    }


def _committed_motion(turn):
    if not turn or not turn.scene_edit:
        return []
    return [
        {"axis": str(op.direction), "metres": op.distance_m}
        for op in turn.scene_edit.operations
        if op.operation == "translate" and op.direction and op.distance_m is not None
    ]


def _committed_edits(turn):
    """Keep only user-facing parameters, never component JSON or object coordinates."""
    if not turn or not turn.scene_edit:
        return []
    result = []
    for index, op in enumerate(turn.scene_edit.operations):
        entry = {}
        color = op.properties.get("color")
        if isinstance(color, str) and color:
            entry["color"] = color
        if op.operation == "rotate" and op.axis and op.angle_deg is not None:
            entry.update(axis=op.axis, degrees=op.angle_deg)
        if entry:
            result.append({"index": index, **entry})
    return result


def finish(run, session, result, *, request_id, receipts):
    s = run.current
    s.outcome = result.get("outcome") or "failed"
    proposed = s.outcome == "plan_ready"
    execution = result.get("execution") or {}
    record_id = s.observed.get("request_id") or request_id
    if execution.get("request_id") not in {None, record_id}:
        raise ValueError("context_request_mismatch")
    status = _commands(execution, s.observed.get("commands", {}))
    if execution.get("effect") == "unknown":
        s.execution_fence = "conversation_recovery_blocked"
    elif (
        execution.get("effect") == "partial"
        or execution.get("simulation_discarded")
        or execution.get("observed_effect") == "partial"
    ):
        s.execution_fence = "execution_partial_requires_new_task"
    if s.step.kind == "robot_task":
        if proposed and (execution or result.get("executed") is True):
            raise ValueError("context_receipt_conflict")
        if result.get("executed") is True and (
            not status
            or set(status.values()) != {"success"}
            or not record_id
            or execution.get("request_id") != record_id
            or execution.get("effect") != "completed"
            or s.outcome not in COMMITTED
            or result.get("scene_commit_status") != "committed"
        ):
            s.execution_fence = "conversation_recovery_blocked"
        elif (
            not s.execution_fence
            and result.get("executed") is not True
            and ("success" in status.values() or s.outcome in COMMITTED)
        ):
            s.execution_fence = "conversation_recovery_blocked"
    confirmed = (
        s.outcome in COMMITTED
        and (s.step.kind != "robot_task" or result.get("executed") is True)
        and not s.execution_fence
    )
    ambiguous = session.fusion_context.get("awaiting_selection")
    scene_digest = digest(session.scene) if session.scene else None
    ops = s.observed.get("operations", s.lineage)
    for p in s.parts:
        turn = s.units.get(p.key)
        if turn is not None:
            p.scene_digest = scene_digest
            p.catalog_revision = getattr(
                session.pipeline.asset_catalog, "revision", None
            )
            if proposed or confirmed:
                p.unresolved = None
            if ambiguous:
                symbols = s.names.get(p.key, {})
                entity = next(
                    (key for key, symbol in symbols.items() if symbol == ambiguous[1]),
                    None,
                )
                if entity:
                    role = StepFields(turn).role_of(entity) or "target"
                    if role == "member":
                        role = "members"
                    p.unresolved = role
                    pool = p.origin.groups.setdefault(role, RoleSet(mode="candidate"))
                    pool.candidate_ids = list(ambiguous[2])
                    pool.selected_ids = []
        operation_ids = [k for k, owner in ops.items() if p.key == owner]
        command_ids = [
            cid
            for cid, op in s.observed.get("commands", {}).items()
            if op in operation_ids
        ]
        revision = run.program.revision
        record = StepRecord(
            step_uid=p.key,
            step_revision=p.origin.revision,
            goal_id=p.origin.goal_id,
            revision=revision.revision,
            segment_id=identity(run.owner, revision.turn, str(s.index)),
            operation_ids=operation_ids,
            command_ids=command_ids,
            command_status={key: status[key] for key in command_ids},
            request_id=record_id,
            before_digest=s.before_digest,
            scene_digest=scene_digest,
            scene_key=(
                session.scene.scene_id,
                session.scene.scene_version,
                session.scene.scene_sub_version,
            )
            if session.scene is not None
            else None,
            affected_ids=s.affected_ids if confirmed else [],
            removed_ids=s.removed_ids if confirmed else [],
            origin=p.origin.model_copy(deep=True),
            command_operations={
                str(cid): s.observed["commands"][cid] for cid in command_ids
            },
            dependencies=dict(p.depends_on),
            edits=_committed_edits(turn) if confirmed else [],
            groups=p.origin.groups,
            motion=_committed_motion(turn) if confirmed else [],
            confirmed=confirmed,
            proposed=proposed,
            receipts=[
                str(
                    r.get("transaction_id")
                    or r.get("transactionID")
                    or identity(str(r))
                )
                for r in receipts
            ],
            error=(result.get("error") or {}).get("code"),
        )
        roles = p.roles if confirmed or proposed else {}
        if roles:
            run.outcomes[p.key] = dict(roles)
        s.step_records[p.key] = TurnFact(
            instruction=p.instruction,
            outcome=s.outcome,
            operations=_operations(turn),
            roles=roles,
            record=record,
        )
    run.facts = [fact for seg in run.segments for fact in seg.step_records.values()]


def _remaining(run, state):
    """Freeze dependencies on committed outputs. Never pin a predicted new object."""
    from .order import static_destination

    completed = {
        f.record.step_uid for f in run.facts if f.record and f.record.confirmed
    }
    saved = []
    for segment in run.segments:
        proposed = (
            {p.key: p for p in segment.parts} if segment.outcome == "plan_ready" else {}
        )
        for unit in segment.parts:
            if unit.key in completed:
                continue
            p = unit.model_copy(deep=True)
            p.origin.after = [key for key in p.origin.after if key not in completed]
            for role, uid in list(p.depends_on.items()):
                if uid not in completed:
                    if anchor := static_destination(p, role, proposed.get(uid)):
                        p.grants[role] = anchor
                        p.origin.result_roles.pop(role)
                        del p.depends_on[role]
                    continue
                source = p.origin.result_roles.pop(role)
                grant = run.outcomes.get(uid, {}).get(source)
                if grant:
                    p.grants[role] = grant
                else:
                    # Lost producer evidence is not a licence to search for a
                    # same-named replacement when the user resumes.
                    p.unresolved = role
                    state.blocked = "context_step_result_unavailable"
                del p.depends_on[role]
            saved.append(p)
    return saved


def finalize(run, session, result, uncertain):
    """Run inside the service's existing atomic checkpoint, never at U/S time."""
    memory = session.conversation_memory
    if not (run.cancelled or run.activated or run.unresolved or uncertain):
        # Failed lease verification, status-only calls etc. do not even
        # migrate a legacy proposal, let alone retire it.
        return
    state = run.snapshot.state.model_copy(deep=True)
    previous = run.snapshot.pending
    # The fallback view for explicit new tasks carries no model-readable
    # handles. Keep the actual previous revision available for retirement.
    if run.snapshot.fresh:
        from .state import read_ledger

        _, previous = read_ledger(memory, run.owner)
    active = list(previous)
    if run.cancelled and result.get("outcome") == "answered":
        state.cancel(run.snapshot.turn, run.snapshot.current, previous)
        active = []
    elif run.activated:
        if run.decision.intent in {"new_task", "follow_up"}:
            run.program.revision.superseded = [p.key for p in previous]
            if state.blocked in {
                "context_step_result_unavailable",
                "context_legacy_proposal_unverified",
                "execution_partial_requires_new_task",
            }:
                state.blocked = None
        active = _remaining(run, state)
        # A failed or unverified physical effect may never be replayed from
        # the beginning just because later clauses have no receipts.
        execution = result.get("execution") or {}
        if execution.get("effect") == "partial" or execution.get(
            "simulation_discarded"
        ):
            state.blocked = "execution_partial_requires_new_task"
        fences = {s.execution_fence for s in run.segments}
        if "execution_partial_requires_new_task" in fences:
            state.blocked = "execution_partial_requires_new_task"
        if (
            "conversation_recovery_blocked" in fences
            or execution.get("effect") == "unknown"
        ):
            state.blocked = "conversation_recovery_blocked"
        state.record(run.program.revision, previous, active, run.facts)
        if not run.facts and result.get("outcome") == "plan_ready":
            # A language-only disposition can keep a draft, never create
            # a verified binding, effect, command or execution proof.
            state.state = "planned_only"
    elif run.unresolved:
        state.unresolved = run.unresolved
        if not state.blocked:
            state.state = "waiting_user"
    if uncertain:
        state.blocked = "conversation_recovery_blocked"
        state.state = "blocked"
    state.check(run.owner, active)
    memory.manifest = state
    memory.pending_context = active
    run.persisted = active
    if run.activated or run.cancelled:
        # Compatibility projection for status displays. V3.1 never reads it
        # to reconstruct a live plan.
        memory.goals.remaining = [p.instruction for p in active]
        memory.goals.queued_goals = []
