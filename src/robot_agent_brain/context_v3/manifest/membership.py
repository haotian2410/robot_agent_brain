"""Withdraw concrete members of an already bound, homogeneous task.

Never turn an exclusion into a new scene search. Other roles, goals and
independent successors retain their existing identities.
"""

from __future__ import annotations

from dataclasses import replace

from ...semantics.noun_index import named_assets
from ...semantics.recovery_frame import StepFields
from ..binding import _roles
from ..contracts import RoleSet


def subset(ptr, keep):
    if not keep or set(keep) - set(ptr.ids):
        raise ValueError("context_exclusion_conflict")
    indexes = [i for i, key in enumerate(ptr.ids) if key in keep]
    return replace(
        ptr,
        ids=tuple(ptr.ids[i] for i in indexes),
        kinds=tuple(ptr.kinds[i] for i in indexes),
        identity=tuple(ptr.identity[i] for i in indexes) if ptr.identity else (),
    )


def _excluded(session, part, ptr, value):
    if (grant := part.grants.get("exclude")) is not None:
        if not set(grant.ids) <= set(ptr.ids):
            raise ValueError("context_exclusion_conflict")
        return set(grant.ids)
    names = named_assets(value, getattr(session.pipeline, "asset_catalog", None))
    kinds = {name for matches in names.values() for name in matches}
    if not kinds:
        # Canonical asset labels are also valid in an English command.
        kinds = {k for k in ptr.kinds if k.casefold() == value.casefold().strip()}
    found = {oid for oid, k in zip(ptr.ids, ptr.kinds, strict=True) if k in kinds}
    if len(found) != 1:
        raise ValueError(
            "context_member_tie" if found else "context_exclusion_conflict"
        )
    return found


def _shrink_task(turn, eliminated):
    """Bypass only edges between homogeneous operations on disjoint members."""
    task = turn.task_intent
    if len({op.task_type for op in task.operations}) != 1:
        raise ValueError("context_exclusion_conflict")
    dropped = {
        op.operation_id: op
        for op in task.operations
        if (op.source or op.target) in eliminated
    }
    remaining = [op for op in task.operations if op.operation_id not in dropped]
    if not dropped or not remaining:
        raise ValueError("context_exclusion_conflict")
    used = {
        getattr(op, key)
        for op in remaining
        for key in ("source", "target", "destination", "reference")
    }
    referenced = {
        r.reference for r in task.spatial_relations if r.subject not in eliminated
    }
    if eliminated & (used | referenced):
        raise ValueError("context_step_dependency_invalid")

    def through(parents, visited):
        for key in parents:
            if key in visited:
                raise ValueError("context_step_dependency_invalid")
            if key in dropped:
                yield from through(dropped[key].depends_on, visited | {key})
            else:
                yield key

    for op in remaining:
        op.depends_on = list(dict.fromkeys(through(op.depends_on, set())))
    task.operations = remaining
    task.entities = [e for e in task.entities if e.entity_id not in eliminated]
    task.spatial_relations = [
        r for r in task.spatial_relations if r.subject not in eliminated
    ]
    for name in ("implicit_quantities", "held_roles", "focus_complements"):
        setattr(turn, name, [k for k in getattr(turn, name) if k not in eliminated])
    for key in eliminated:
        turn.role_exclusions.pop(key, None)
        turn.selection_pools.pop(key, None)
    for key in dropped:
        turn.operation_steps.pop(key, None)


def withdraw(session, part, turn, role, delta):
    """Return False when this is a descriptive filter for an unbound noun."""
    ptr = part.roles.get(role)
    if not ptr or "exclude" not in delta or role not in {"target", "members", "source"}:
        return False
    frame = StepFields(turn)
    if not frame.robot:
        return False
    if len(delta) != 1 or ptr.hand:
        raise ValueError("context_exclusion_conflict")
    slots = _roles(frame, role)
    actual = {oid for name in slots for oid in part.bindings.get(name, ())}
    if actual != set(ptr.ids):
        raise ValueError("context_exclusion_conflict")
    omitted = _excluded(session, part, ptr, delta["exclude"])
    retained = actual - omitted
    remaining = subset(ptr, retained)
    eliminated = set()
    for ent in frame.entities:
        key = ent.entity_id
        if key not in slots:
            continue
        prior = part.bindings.get(key, ())
        ids = [oid for oid in prior if oid not in omitted]
        if not ids:
            eliminated.add(key)
            part.bindings.pop(key, None)
        elif len(ids) != len(prior):
            from .edits import _quantity

            _quantity(turn, ent, len(ids))
            ent.scene_object_ids = list(ids)
            part.bindings[key] = ids
    if eliminated:
        _shrink_task(turn, eliminated)
    part.grants.pop("exclude", None)
    for key in (role, "focus"):
        if part.roles.get(key) == ptr:
            part.roles[key] = remaining
    part.grants[role] = remaining
    group = part.origin.groups.setdefault(role, RoleSet())
    group.selected_ids = list(remaining.ids)
    group.excluded_ids = list(dict.fromkeys([*group.excluded_ids, *sorted(omitted)]))
    return True


def verified_withdrawal(previous, current, changes):
    """Only permit a strict ordered subsequence whose members are unchanged."""
    if not (previous.task_intent and current.task_intent and len(changes) == 1):
        return False
    role, delta = next(iter(changes.items()))
    if set(delta) != {"exclude"} or role not in {"source", "target", "members"}:
        return False
    old = previous.task_intent.operations
    new = current.task_intent.operations
    selected = {op.operation_id for op in new}
    kept = [op for op in old if op.operation_id in selected]
    return 0 < len(new) == len(kept) < len(old) and all(
        a.model_dump(exclude={"depends_on"}) == b.model_dump(exclude={"depends_on"})
        for a, b in zip(kept, new, strict=True)
    )
