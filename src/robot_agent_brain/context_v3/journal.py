"""Convert binding and commit evidence into durable semantic facts."""

from __future__ import annotations

from ..semantics.recovery_frame import StepFields
from ..web.protocol import digest
from .contracts import Pending, TurnFact
from .projection import present

COMMITTED = frozenset({"scene_updated", "simulation_completed", "robot_configured", "answered"})


def capture(session, result):
    """Capture a successful domain result before publication, not an execution fact."""
    run = session.fusion_context["cd"]
    if hasattr(run,"program"):
        from .manifest.effects import capture as capture_units
        return capture_units(run,session,result)
    s = run.current
    if result.status != "accepted" or not session.scene:
        return
    if result.grounded_task:
        ground = result.grounded_task
        s.bindings = {e.entity_id: list(e.scene_object_ids) for e in ground.entities}
        for role in ("source", "destination", "target", "reference"):
            p = present(
                session,
                run.owner,
                [oid for op in ground.operations for oid in s.bindings.get(getattr(op, role, None), [])],
            )
            if p:
                s.roles[role] = p
    focus = present(session, run.owner, result.focus_object_ids or ())
    if not focus:
        focus = s.roles.get("source") or s.roles.get("target")
    if focus:
        s.roles["focus"] = focus
        if (
            s.turn.scene_edit
            and any(op.operation == "add" for op in s.turn.scene_edit.operations)
            or s.turn.arrangement_spec
            and s.turn.arrangement_spec.operation == "create"
        ):
            created = present(session, run.owner, [i for i in focus.ids if i not in s.before])
            if created:
                s.roles["created_set"] = created


def _operations(turn):
    if not turn or turn.status != "accepted":
        return []
    frame = StepFields(turn)
    if frame.robot:
        return [op.task_type.value for op in frame.operations]
    if frame.edit:
        return [str(op.operation) for op in frame.operations]
    if frame.layout:
        return [str(frame.layout.operation)]
    return [turn.turn_kind.value]


def finish(session, result, *, request_id=None, receipts=()):
    run = session.fusion_context["cd"]
    if hasattr(run,"program"):
        from .manifest.effects import finish as finish_units
        return finish_units(run,session,result,request_id=request_id,receipts=receipts)
    s = run.current
    s.outcome = result.get("outcome")
    fact = TurnFact(
        instruction=s.step.instruction,
        outcome=s.outcome or "failed",
        operations=_operations(s.turn),
        roles=s.roles,
    )
    if s.outcome in COMMITTED and s.roles.get("focus"):
        run.outcomes[s.parts[-1].key] = s.roles["focus"]
    # Replace a technical retry of this one step, never a previous step.
    run.facts[s.index - 1 :] = [fact]


def _pending(session, run):
    """Retain the suffix verbatim. No regex on the completed prefix."""
    saved = []
    aliases = {}
    for s in run.segments:
        if s.outcome in COMMITTED:
            continue
        ambiguous = session.fusion_context.get("awaiting_selection") if s is run.current else None
        if s.turn is not None and s.turn.status == "accepted":
            key = s.parts[-1].key
            for p in s.parts:
                aliases[p.key] = key
            slot = StepFields(s.turn).role_of(ambiguous[1]) if ambiguous else None
            conditions = {k: v for part in s.parts for k, v in part.conditions.items()}
            if ambiguous:
                slot = slot or "target"
            saved.append(
                Pending(
                    key=key,
                    route=s.step.kind.value,
                    instruction=s.step.instruction,
                    clauses=s.clauses,
                    canonical=s.turn.model_dump(mode="json"),
                    bindings=s.bindings,
                    roles=s.roles,
                    conditions=conditions,
                    unresolved=slot,
                    prohibitions=sorted({a for part in s.parts for a in part.prohibitions}),
                    scene_digest=digest(session.scene) if session.scene else None,
                    catalog_revision=getattr(session.pipeline.asset_catalog, "revision", None),
                )
            )
        else:
            for part in s.parts:
                untouched = part.model_copy(deep=True)
                for role, producer in list(untouched.depends_on.items()):
                    if producer in run.outcomes:
                        untouched.grants[role] = run.outcomes[producer]
                        del untouched.depends_on[role]
                saved.append(untouched)
    remap = {p.key: f"p{i}" for i, p in enumerate(saved, 1)}
    for p in saved:
        p.key = remap[p.key]
        p.depends_on = {
            role: remap.get(aliases.get(old, old), "unavailable") for role, old in p.depends_on.items()
        }
    return saved


def finalize(session, result, uncertain):
    ctx = session.fusion_context
    run = ctx.get("cd")
    if hasattr(run,"program"):
        return run.finalize(session,result,uncertain)
    if not run or not run.verified or ctx.get("intent") == "status":
        return
    memory = session.conversation_memory
    execution = result.get("execution") or {}
    if uncertain or execution.get("simulation_discarded") or execution.get("effect") == "partial":
        memory.pending_context = []
        return
    memory.pending_context = _pending(session, run)
