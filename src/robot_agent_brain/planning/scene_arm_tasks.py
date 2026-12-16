"""Plan the controller's 2.0 tasks for two independently bound scene arms."""
from itertools import permutations
from math import dist

from ..contracts.commands_atomic import AtomicCommandsFile, ControlTaskCommand
from ..scene.component_access import SceneIndex
from .skill_planner_router import PlanningTrace
from .atomic_plan_validator import AtomicPlanValidator, PLACEMENT_EDGE_OFFSET_M


# Default edge clearance for opposite-side placements in a shared work area.
SHARED_PLACEMENT_EDGE_OFFSET_M = .035


def dual_bindings(scene):
    if scene is None:
        return {}
    config = scene.raw_document().get("scene_config") or {}
    rows = config.get("arms", [])
    if config.get("arm_count") != 2 or len(rows) != 2:
        return {}
    arms = {row["arm_name"]: row["object_id_in_scene"] for row in rows}
    if (set(arms) != {"arm1", "arm2"} or len(set(arms.values())) != 2
            or any(row.get("arm_in_robot") != "arm1" for row in rows)):
        return {}
    index = SceneIndex(scene)
    if set(arms.values()) != index.arm_root_ids():
        return {}
    return arms


def plan_dual_scene(request_id, task, scene, holding_by_arm=None, *, assets=None, arm_usage="unspecified"):
    """Choose arms from explicit side labels or minimum total base-to-target distance."""
    held = holding_by_arm or {}
    arms = dual_bindings(scene)
    index = SceneIndex(scene)
    objects = {e.entity_id: e.scene_object_id for e in task.entities}
    ops = task.operations
    pour = len(ops) == 1 and ops[0].task_type == "pour_water"
    if pour:
        targets = [objects[ops[0].source], objects[ops[0].destination]]
        explicit = [ops[0].arm, None]
    elif len(ops) in (1, 2) and all(op.task_type in {"grasp", "pick_and_place", "release"} for op in ops):
        if len(ops) == 1 and arm_usage == "both_required":
            raise ValueError("dual_recipe_capability_unsupported: 当前不支持两臂共同抓放同一个物体")
        targets = [objects[op.source or op.target] for op in ops]
        explicit = [op.arm for op in ops]
    else:
        raise ValueError("dual_recipe_capability_unsupported: 当前场景支持单手抓放、两臂分别抓放和协作倾倒")
    if len(set(targets)) != len(targets):
        raise ValueError("dual_arm_target_conflict")
    def position(oid):
        transform = index.transform(oid)
        if transform is None or transform.parent is not None:
            raise ValueError("dual_arm_assignment_requires_world_pose")
        return transform.position

    options = []
    for order in permutations(sorted(arms), len(targets)):
        if any(held.get(arm) not in (None, obj) or
               (not pour and ops[i].task_type == 'release' and held.get(arm) != obj) or
               (obj in held.values() and (held.get(arm) != obj or pour or ops[i].task_type == 'grasp'))
               for i, (arm, obj) in enumerate(zip(order, targets))):
            continue
        if any(side in ("left", "right") and side not in index.object(arms[arm]).object_name_in_scene.casefold()
               for side, arm in zip(explicit, order)):
            continue
        options.append((sum(dist(position(arms[arm]), position(obj))
                            for arm, obj in zip(order, targets)), order))
    if not options:
        raise ValueError("dual_arm_assignment_required: 没有符合指定手臂和当前持物状态的可用机械臂")
    order = min(options)[1]
    rows, owners = [], []
    def add(op, skill, params, **fields):
        cid = str(len(rows) + 1)
        rows.append(ControlTaskCommand(command_id=cid, skill_name=skill, parameters=params, **fields))
        owners.append(dict(command_id=cid, operation_id=op.operation_id, operation_index=ops.index(op)+1))
        return cid

    shared_placement = False
    if len(ops) == 2 and all(held.get(arm) == obj for arm, obj in zip(order, targets)):
        sites = [op.placement_target for op in ops]
        destinations = [op.destination_entity or (site.reference if site else None)
                        for op, site in zip(ops, sites)]
        sides = {AtomicPlanValidator._placement_direction(site) for site in sites}
        shared_placement = (destinations[0] is not None and destinations[0] == destinations[1]
                            and sides in ({"left", "right"}, {"front", "behind"}))

    assignment = list(enumerate(zip(order, targets)))
    if shared_placement and not any(op.depends_on for op in ops):
        # Match the shared scheduler's stable arm order for independent moves.
        assignment.sort(key=lambda item: item[1][0])
    done = {}
    clearance = None
    for i, (arm, obj) in assignment:
        op = ops[0] if pour else ops[i]
        deps = [done[d] for d in op.depends_on]
        if clearance is not None and clearance not in deps:
            deps.append(clearance)
        pickup = {"target": obj, "distance": 0.05}
        if op.task_type in {"release", "pick_and_place"}:
            placement = op.placement_target
            destination = op.destination_entity or (placement.reference if placement else None)
            if destination not in objects:
                raise ValueError("dual_release_destination_required")
            place = {"target": objects[destination]}
            AtomicPlanValidator._check_placement_relation(placement)
            side = AtomicPlanValidator._placement_direction(placement)
            if side:
                distance = SHARED_PLACEMENT_EDGE_OFFSET_M if shared_placement else PLACEMENT_EDGE_OFFSET_M
                if placement.offset:
                    from ..scene.placement_offset import control_landing
                    side, distance = control_landing(placement, scene, assets, obj, place['target'], arm_id=arms[arm])
                place.update(relation=side, distance_m=distance)
            if held.get(arm) == obj:
                done[op.operation_id] = add(op, "PlaceOn", place, arm=arm, depends_on=deps)
            else:
                done[op.operation_id] = add(op, "PickAndPlace", {"PickUp": pickup,
                    "PlaceOn": place}, arm=arm, depends_on=deps)
        else:
            done[op.operation_id] = add(op, "PickUp", pickup, arm=arm, depends_on=deps)
        if shared_placement and clearance is None:
            # Clear this wrist before the other tool enters the same work area.
            clearance = add(op, "move_to", {"target": "home"}, arm=arm,
                            depends_on=[done[op.operation_id]])
    if pour:
        op = ops[0]
        pickups = [row.command_id for row in rows]
        tilt = add(op, "Pour", dict(source=targets[0], target=targets[1]),
                   pouring_arm=order[0], receiving_arm=order[1], depends_on=pickups)
        # The Brain's pour operation includes setting the containers down.
        releases = []
        for arm, obj, pickup_id, site in zip(order, targets, pickups, (op.target, op.reference)):
            placement = {"target": objects[site]} if site else {"target": obj, "return_to_pickup": pickup_id}
            releases.append(add(op, "PlaceOn", placement, arm=arm, depends_on=[tilt]))
        add(op, "move_to", {"target": "home"}, arm="both", depends_on=releases)
    commands = AtomicCommandsFile(request_id=request_id, scene_id=scene.scene_id,
                                  scene_version=scene.scene_version, commands=rows)
    trace = PlanningTrace("recipe", used_planner="recipe", normalized=commands,
                          validation={"valid": True, "command_operation_map": owners})
    return commands, trace
