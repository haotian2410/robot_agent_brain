"""Lazy domain execution and explicit origin maps for a contiguous control segment."""

from __future__ import annotations

from ...contracts.turn import BrainTurn
from ...semantics.recovery_frame import StepFields
from ...web.protocol import digest
from ..binding import _roles, authorize
from ..projection import resolve
from ..sequence import combine
from .edits import amend_step
from .members import record_groups
from .state import creates_members


def _bound(session, part, refs):
    """A proffered alias never bypasses scope, candidate or live scene checks."""
    turn = BrainTurn.model_validate(part.canonical)
    if turn.turn_kind != part.route or turn.instruction != part.instruction:
        raise ValueError("context_step_mismatch")
    if part.catalog_revision and part.catalog_revision != getattr(
        session.pipeline.asset_catalog, "revision", None
    ):
        raise ValueError("failure_context_candidate_snapshot_changed")
    if part.scene_digest and (
        session.scene is None or part.scene_digest != digest(session.scene)
    ):
        # A subsequent local edit can replace a same-name entity. A complete
        # set of old identifiers must be live before treating it as the same.
        if not part.roles or part.unresolved:
            raise ValueError("failure_context_candidate_snapshot_changed")
    if refs:
        table_id = None
        if (
            turn.scene_edit
            and refs.keys() & {"reference", "destination"}
            and any(op.reference == "table" for op in turn.scene_edit.operations)
        ):
            table_id = session.pipeline._understanding_scene_context(session.scene).get(
                "primary_table_object_id"
            )
        turn = authorize(
            turn,
            refs,
            session.scene,
            grounder=session.pipeline.grounder,
            scoped=True,
            primary_table_id=table_id,
            original=bool(
                turn.scene_edit and turn.scene_edit.scene_basis == "original"
            ),
        )
    if part.conditions.get("source.first"):
        from ...session.pending_proposal import PendingTransfer

        if not turn.task_intent or len(turn.task_intent.operations) != 1:
            raise ValueError("context_member_priority_invalid")
        op = turn.task_intent.operations[0]
        members = part.bindings.get(op.source, ())
        destinations = part.bindings.get(op.destination, ())
        if len(members) < 2 or len(destinations) != 1:
            raise ValueError("context_member_priority_invalid")
        transfer = PendingTransfer(
            turn=turn,
            scene_digest=part.scene_digest,
            members=members,
            destination=destinations[0],
        )
        chosen = transfer.bindings(
            part.conditions["source.first"],
            session.scene,
            scene_digest=digest(session.scene),
            revision=getattr(session.pipeline.asset_catalog, "revision", None),
        )
        if not chosen:
            raise ValueError("context_member_tie")
        part.bindings.update(chosen)
    return turn


def _restrict(turn, part, operations):
    """Independent units may share entity labels in a single U. Keep all
    selector anchors reachable from this unit and no other participant."""
    local = turn.model_copy(deep=True)
    task = local.task_intent
    task.instruction = local.instruction = part.instruction
    task.operations = [op for op in task.operations if op.operation_id in operations]
    if not task.operations:
        raise ValueError("context_operation_origin_missing")
    used = set()
    for op in task.operations:
        op.depends_on = [k for k in op.depends_on if k in operations]
        used.update(
            v for v in (op.source, op.target, op.reference, op.destination) if v
        )
    while True:
        anchors = {
            r.reference
            for r in task.spatial_relations
            if r.subject in used and r.reference
        }
        if anchors <= used:
            break
        used.update(anchors)
    task.entities = [e for e in task.entities if e.entity_id in used]
    task.spatial_relations = [r for r in task.spatial_relations if r.subject in used]
    for field in ("held_roles", "implicit_quantities", "focus_complements"):
        setattr(local, field, [key for key in getattr(local, field) if key in used])
    local.role_exclusions = {
        k: v for k, v in local.role_exclusions.items() if k in used
    }
    local.selection_pools = {
        k: v for k, v in local.selection_pools.items() if k in used
    }
    local.operation_steps = {}
    return BrainTurn.model_validate(local.model_dump(mode="json"))


def _lineage(segment, turn):
    """No positional inference. One semantic action may own several U operations."""
    if len(segment.parts) == 1:
        part = segment.parts[0]
        segment.lineage = {
            op.operation_id: part.key
            for op in StepFields(turn).operations
            if op.operation_id
        }
        segment.names[part.key] = {
            e.entity_id: e.entity_id for e in StepFields(turn).entities
        }
        return {part.key: turn.model_copy(deep=True)}
    expected = list(segment.step_units)
    operations = turn.task_intent.operations
    if turn.operation_steps.keys() != {op.operation_id for op in operations}:
        raise ValueError("context_operation_origin_missing")
    groups = []
    for op in operations:
        key = turn.operation_steps[op.operation_id]
        if not groups or groups[-1] != key:
            groups.append(key)
    if groups != expected:
        raise ValueError("context_operation_order_invalid")
    units = {}
    local = {f"u{i}": p for i, p in enumerate(segment.parts, 1)}
    for op in operations:
        unit = local[turn.operation_steps[op.operation_id]]
        segment.lineage[op.operation_id] = unit.key
    for k, part in local.items():
        ops = {op_id for op_id, alias in turn.operation_steps.items() if alias == k}
        value = _restrict(turn, part, ops)
        if k != "u1":
            value.initial_robot_asset = None
            value.robot_setup_request = None
        units[part.key] = value
        segment.names[part.key] = {
            e.entity_id: e.entity_id for e in value.task_intent.entities
        }
    return units


def _check_dependency(segment, part, turn):
    """Same-segment references share a selected identity, never a predicted pose."""
    for role, uid in part.depends_on.items():
        if uid not in segment.units:
            continue
        source = part.origin.result_roles[role]
        prior = StepFields(segment.units[uid])
        if source == "focus":
            source = "source" if prior.subjects_for("source") else "target"
        ids = _roles(prior, source)
        uses = _roles(StepFields(turn), role)
        if len(ids) != 1 or len(uses) != 1:
            raise ValueError("context_step_dependency_invalid")
        src = next(iter(ids))
        dst = next(iter(uses))
        actual = segment.names[part.key][dst]
        expected = segment.names[uid][src]
        if actual == expected:
            continue
        # Separate U scopes never share symbol names. An equivalence proof
        # requires the already selected IDs, the authorized pointer, and the
        # receiving role's concrete IDs all to coincide.
        grant = segment.unit_refs.get(part.key, {}).get(role)
        selected = segment.bindings.get(expected)
        received = next(
            e.scene_object_ids for e in StepFields(turn).entities if e.entity_id == dst
        )
        if (
            not selected
            or not grant
            or tuple(selected) != grant.ids
            or tuple(received) != grant.ids
            or tuple(segment.bindings.get(actual, received)) != grant.ids
        ):
            raise ValueError("context_intra_segment_identity_conflict")


def _register(segment, part, turn):
    segment.run.audit(part, turn)
    # A route may offer a result that this particular typed action never
    # produces. Check the promise before applying the producing action.
    program = segment.run.program
    if turn.status == "accepted":
        required = program.required_results.get(part.key, ())
        if "created_set" in required and not creates_members(turn):
            raise ValueError(
                f"context_result_role_invalid:{program.assignment(part.key).id}.created_set"
            )
        if (
            "reference" in required
            and turn.scene_edit
            and not any(op.reference for op in turn.scene_edit.operations)
        ):
            raise ValueError(
                f"context_result_role_invalid:{program.assignment(part.key).id}.reference"
            )
    record_groups(part, turn)
    _check_dependency(segment, part, turn)
    part.canonical = turn.model_dump(mode="json")
    segment.units[part.key] = turn


def _named_roles(part):
    """Project only attested user nouns for a step with no usable U yet.

    The previous clause can still contain a pronoun. Its referent supplied by
    the user is a role value, not a previous chat message or an instance grant.
    """
    names = {}
    for role, delta in part.origin.changes.items():
        if "name" not in delta:
            continue
        source = part.origin.fields.get(role + ".name")
        name = delta["name"]
        if (
            not source
            or source.value != name
            or not isinstance(name, str)
            or not name.strip()
            or name.casefold() not in source.quote.casefold()
        ):
            raise ValueError(f"context_field_evidence_missing:{role}.name")
        names[role] = name
    return names


def begin(segment, session):
    run = segment.run
    segment.before_digest = digest(session.scene) if session.scene is not None else None
    segment.affected_ids.clear()
    segment.removed_ids.clear()
    segment.before = (
        {o.object_id_in_scene for o in session.scene.objects}
        if session.scene
        else set()
    )
    segment.outcome = None
    segment.turn = None
    segment.ready = False
    for attr in (
        "bindings",
        "refs",
        "roles",
        "units",
        "lineage",
        "names",
        "step_records",
        "unit_refs",
    ):
        getattr(segment, attr).clear()
    internal = {p.key: p for p in segment.parts}
    for p in segment.parts:
        refs = dict(p.grants)
        for role, uid in p.depends_on.items():
            if uid in internal:
                # A previously grounded (but not executed) producer has
                # reliable object identity. It supplies no predicted pose.
                output = p.origin.result_roles[role]
                if confirmed_identity := internal[uid].roles.get(output):
                    refs[role] = confirmed_identity
                continue
            actual = run.outcomes.get(uid, {}).get(p.origin.result_roles[role])
            if not actual:
                raise ValueError("context_step_result_unavailable")
            refs[role] = actual
        for ptr in (*refs.values(), *p.roles.values()):
            resolve(session, run.owner, ptr)
        segment.unit_refs[p.key] = refs
    parts = segment.parts
    ordinary = not any(p.canonical or p.origin.changes for p in parts)
    if ordinary and (len(parts) == 1 or not any(segment.unit_refs.values())):
        if len(parts) == 1:
            segment.refs = segment.unit_refs[parts[0].key]
        else:
            segment.step_units = {
                f"u{i}": p.instruction for i, p in enumerate(parts, 1)
            }
        return None
    # Reuse previously verified structures. U only handles previously unread
    # clauses. A changed field never authorizes a reparse of the other units.
    # A later clarification or failed audit must not leave a provisional U in
    # the resumable ledger. Keep deferred amendments private until registration.
    staged = {
        p.key: p.model_copy(deep=True)
        for p in parts
        if not p.canonical and p.origin.changes
    }
    if staged:
        parts = [staged.get(p.key, p) for p in parts]
    # Batch every unread unit in the same segment. Bind grants per unit only
    # after restoring operation ownership, never via a segment-wide union.
    unread = [p for p in parts if not p.canonical]
    parsed = {}
    if len(unread) > 1 and getattr(session.pipeline, "v4_variant", None):
        from ..binding import public_roles
        steps = {f"u{i}": p.instruction for i,p in enumerate(unread, 1)}
        grants = {key: {"references":public_roles(segment.unit_refs[p.key]), "names":_named_roles(p)}
                  for key,p in zip(steps, unread)}
        combined = session.pipeline.understand_turn(
            "；".join(steps.values()), scene=session.scene, step_kind="robot_task",
            resolved_roles={}, step_units=steps, unit_grants=grants, mode_context=session.mode_context())
        if combined.status != "accepted":
            return combined
        lineage = combined.operation_steps
        if list(dict.fromkeys(lineage[op.operation_id] for op in combined.task_intent.operations)) != list(steps):
            raise ValueError("context_operation_order_invalid")
        for key, part in zip(steps, unread):
            parsed[part.key] = _restrict(combined, part, {oid for oid, unit in lineage.items() if unit == key})
    pairs = []
    for p in parts:
        refs = segment.unit_refs[p.key]
        if p.canonical:
            turn = _bound(session, p, refs)
        else:
            names = _named_roles(p)
            turn = parsed.get(p.key) or session.pipeline.understand_turn(
                p.instruction,
                **({"mode_context":session.mode_context()} if getattr(session.pipeline, "v4_variant", None) else {}),
                scene=session.scene,
                step_kind=p.route,
                resolved_roles=refs,
                **({"role_names": names} if names else {}),
            )
            if turn.status != "accepted":
                # Propagate the real question or capability boundary through
                # the ordinary no-effect exit. Do not plan the earlier pairs.
                return turn
            if p.origin.changes:
                turn = amend_step(session, p, run.snapshot.state, base=turn)
        pairs.append((turn, p.bindings))
    if len(parts) == 1:
        segment.turn, segment.bindings = pairs[0]
        _lineage(segment, segment.turn)
    else:
        segment.turn, segment.bindings = combine(
            pairs,
            segment.step.instruction,
            unit_keys=[p.key for p in parts],
            lineage=segment.lineage,
            scoped_names=segment.names,
        )
    for i, p in enumerate(parts):
        _register(segment, p, pairs[i][0])
    if staged:
        segment.parts[:] = parts
        actions = run.program.actions
        actions[:] = [staged.get(p.key, p) for p in actions]
    segment.ready = True
    return segment.turn


def check_turn(segment, turn):
    if segment.ready:
        if turn != segment.turn:
            raise ValueError("context_step_mismatch")
        return
    if turn.status != "accepted":
        return
    units = _lineage(segment, turn)
    for part in segment.parts:
        _register(segment, part, units[part.key])
    segment.turn = turn.model_copy(deep=True)
    segment.ready = True
