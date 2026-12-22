"""Compose typed robot clauses, never plans or previously exported commands."""

from __future__ import annotations

from ..contracts.task_intent import TaskIntent
from ..contracts.turn import BrainTurn


def combine(pairs, instruction, *, unit_keys=None, lineage=None, scoped_names=None):
    """Scope symbols to their own U result. Only a serial edge joins the scopes.

    Explicit local IDs remain on the corresponding noun, so equivalent names
    in another step can't silently replace the user's choice.
    """
    operations, entities, relations, bindings = [], [], [], {}
    scoped_lists = {field: [] for field in ("held_roles", "focus_complements", "implicit_quantities")}
    exclusions, pools = {}, {}
    barrier = []
    base = None
    arm_usage = "unspecified"
    for index, (turn, incoming) in enumerate(pairs, 1):
        task = turn.task_intent
        if not task or not task.operations or turn.status != "accepted":
            raise ValueError("context_segment_incomplete")
        if not base:
            base = turn
        elif (
            turn.initial_robot_asset
            or turn.robot_setup_request
            or turn.asset_catalog_revision != base.asset_catalog_revision
        ):
            raise ValueError("context_segment_config_changed")
        if task.arm_usage != "unspecified":
            arm_usage = task.arm_usage
        names = {e.entity_id: f"s{index}_{e.entity_id}" for e in task.entities}
        ids = {op.operation_id: f"op-{index}-{i}" for i, op in enumerate(task.operations, 1)}
        if unit_keys is not None:
            if (len(unit_keys)!=len(pairs) or len(set(unit_keys))!=len(unit_keys)
                    or len(ids)!=len(task.operations) or lineage is None or scoped_names is None):
                raise ValueError("context_operation_origin_invalid")
            key=unit_keys[index-1]
            lineage.update({op_id:key for op_id in ids.values()})
            scoped_names[key]=names
        # These constraints live on BrainTurn, outside the TaskIntent payload.
        # Never leave a stale key, or silently drop a later clause's constraints.
        for field, values in scoped_lists.items():
            keys = getattr(turn, field)
            if not set(keys) <= names.keys():
                raise ValueError("context_reference_role_missing")
            values.extend(names[key] for key in keys)
        if not (turn.role_exclusions.keys() | turn.selection_pools.keys()) <= names.keys():
            raise ValueError("context_reference_role_missing")
        exclusions.update({names[key]: terms for key, terms in turn.role_exclusions.items()})
        pools.update({names[key]: size for key, size in turn.selection_pools.items()})
        for e in task.entities:
            scoped = names[e.entity_id]
            entities.append(e.model_copy(deep=True, update={"entity_id": scoped}))
            if e.entity_id in incoming:
                bindings[scoped] = list(incoming[e.entity_id])
        for r in task.spatial_relations:
            rel = r.model_copy(deep=True)
            for key in ("subject", "reference"):
                old = getattr(rel, key)
                if old in names:
                    setattr(rel, key, names[old])
            relations.append(rel)
        # A dual-arm clause can have several independent terminal actions.
        # Each root of the next clause must wait for all of them.
        parents = {key for op in task.operations for key in op.depends_on}
        for original in task.operations:
            op = original.model_copy(deep=True)
            op.operation_id = ids[original.operation_id]
            op.depends_on = [ids[k] for k in original.depends_on] or list(barrier)
            for key in ("source", "target", "destination", "reference"):
                old = getattr(op, key)
                if old in names:
                    setattr(op, key, names[old])
            target = op.placement_target
            if target and target.reference in names:
                target.reference = names[target.reference]
            for m in (op.measurement, getattr(getattr(target, "offset", None), "measurement", None)):
                if m:
                    m.operation_id = op.operation_id
            operations.append(op)
        barrier = [scoped for key, scoped in ids.items() if key not in parents]
    if not operations:
        raise ValueError("context_segment_empty")
    merged = TaskIntent(
        instruction=instruction,
        arm_usage=arm_usage,
        operations=operations,
        entities=entities,
        spatial_relations=relations,
    )
    updated = base.model_copy(
        update=dict(instruction=instruction, task_intent=merged, role_exclusions=exclusions,
                    operation_steps={}, selection_pools=pools, **scoped_lists)
    )
    return BrainTurn.model_validate(updated.model_dump(mode="json")), bindings
