"""Identity-based order constraints for the still-active part of a proposal.

These use the verified pre-revision bindings. A matching noun or the serial
edge of a command batch alone is never evidence of a physical dependency.
"""

from __future__ import annotations

from ...contracts.turn import BrainTurn


def access_edges(rows):
    """Yield (producer, consumer, required) only for an observed shared ID.

    An earlier opening supplies access; a later close must not jump ahead
    of a surviving consumer. Withdrawing a consumer itself is safe. Holding
    references are directional unless the producer was already confirmed.
    """
    opened, access, held = {}, {}, {}
    for step in rows:
        if step.route != "robot_task" or not step.canonical or not step.bindings:
            continue
        task = BrainTurn.model_validate(step.canonical).task_intent
        if not task:
            continue
        for op in task.operations:
            if op.task_type in {"open", "close"}:
                for mechanism in step.bindings.get(op.reference or op.target, ()):
                    if prior := opened.get(mechanism):
                        yield prior, step.key, False
                    for user in access.pop(mechanism, set()):
                        yield user, step.key, False
                    if op.task_type == "open":
                        opened[mechanism] = step.key
                    else:
                        opened.pop(mechanism, None)
            elif op.task_type == "grasp":
                for obj in step.bindings.get(op.target or op.source, ()):
                    held[obj] = step.key
            elif op.task_type in {"release", "pick_and_place", "pour_water"}:
                for obj in step.bindings.get(op.source or op.target, ()):
                    if grasp := held.get(obj):
                        yield grasp, step.key, True
                        if op.task_type != "pour_water":
                            held.pop(obj, None)
                placement = op.placement_target
                if placement and placement.relation == "inside":
                    for mechanism in step.bindings.get(op.destination_entity, ()):
                        access.setdefault(mechanism, set()).add(step.key)
                        if prior := opened.get(mechanism):
                            yield prior, step.key, True


def verify_order(previous, order):
    if order == [p.key for p in previous]:
        return
    index = {uid: i for i, uid in enumerate(order)}
    for before, after, required in access_edges(previous):
        if before == after or after not in index:
            continue
        if before not in index:
            if not required:
                continue
        elif index[before] < index[after]:
            continue
        raise ValueError("context_step_dependency_invalid:" + before + "->" + after)


def static_destination(p, role, producer):
    """Reuse a proven shared landmark, never a predicted transform.

    An explicit 'after' edge survives. It is only the identity reference
    that can be frozen. Other roles remain live data dependencies.
    """
    if (
        not producer
        or role != "destination"
        or p.origin.result_roles.get(role) != "destination"
    ):
        return None
    ptr = producer.roles.get(role)
    if not ptr or not ptr.identity or len(ptr.ids) != 1 or p.roles.get(role) != ptr:
        return None
    for step in (producer, p):
        if not step.canonical or step.route != "robot_task":
            return None
        task = BrainTurn.model_validate(step.canonical).task_intent
        if not task or any(
            op.task_type != "pick_and_place"
            or tuple(step.bindings.get(op.destination, ())) != ptr.ids
            or set(step.bindings.get(op.source, ())).intersection(ptr.ids)
            for op in task.operations
        ):
            return None
    return ptr
