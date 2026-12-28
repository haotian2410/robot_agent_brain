"""Deterministic task compilation after identity, set and unit resolution."""

from ..contracts.commands_atomic import (
    DEFAULT_LINEAR_STROKE_M,
    AtomicCommandsFile,
    ControlTaskCommand,
)
from ..errors import BrainError
from ..planning.atomic_plan_validator import (
    PLACEMENT_EDGE_OFFSET_M,
    AtomicPlanValidator,
)
from ..planning.atomic_planner import handle_skill
from ..planning.skill_planner_router import PlanningTrace
from ..scene.component_access import SceneIndex
from .catalog import TaskSkillCatalog as Catalog


def compile_single(request_id, task, scene, assets, held=None):
    if any(getattr(op,"visual_target",None) for op in task.operations):
        raise ValueError("visual_preview_only")
    ids = {e.entity_id: e.scene_object_id for e in task.entities}
    from ..planning.atomic_plan_validator import (
        PUT_LATERAL_DIRECTIONS,
        SURFACE_CATEGORIES,
    )
    from ..planning.atomic_planner import AtomicPlanner
    from ..scene.placement_offset import require_native_landing_basis

    categories = {e.entity_id: e.category for e in task.entities}
    for op in task.operations:
        site = op.placement_target
        require_native_landing_basis(site)
        dest = op.destination_entity or (site.reference if site else None)
        if (
            AtomicPlanValidator._placement_direction(site) in PUT_LATERAL_DIRECTIONS
            and categories.get(dest, "").casefold() in SURFACE_CATEGORIES
        ):
            # Legacy relative carry has no task-skill equivalent. Never emit a put
            # beyond a table edge or ask the model to synthesize a primitive chain.
            legacy = AtomicPlanner(mode="recipe", assets=assets)
            return legacy.plan(
                request_id, task, scene, held_object=held
            ), legacy.last_trace
    index = SceneIndex(scene)
    rows, owners, predicted, skipped = [], [], {}, []
    for n, op in enumerate(task.operations, 1):
        skill = Catalog.by_operation.get(op.task_type)
        if not skill or not skill.control_mapping("sim_truth", 1):
            raise BrainError(
                "atomic_capability_unsupported", "skill_planning", str(op.task_type)
            )
        cid = str(len(rows) + 1)
        if skill.effect in ("open", "close"):
            if held is not None:
                raise BrainError(
                    "atomic_plan_gripper_occupied", "skill_planning", "操作机构前需空手"
                )
            row = handle_skill(
                cid,
                op,
                ids[op.reference or op.target],
                index,
                assets,
                op.mechanism_layer or "",
                predicted,
                None,
                {"distance": op.distance_m or DEFAULT_LINEAR_STROKE_M},
            )
        else:
            item = ids[op.source or op.target]
            if held not in (None, item):
                raise BrainError(
                    "atomic_plan_gripper_occupied",
                    "skill_planning",
                    "当前持物与目标不同",
                )
            pickup = {"target": item}
            name = skill.control_mapping("sim_truth", 1)
            if skill.effect == "acquire":
                if held == item:
                    skipped.append(op.operation_id)
                    continue
                params, held = pickup, item
            else:
                if skill.effect == "release" and held != item:
                    raise BrainError(
                        "atomic_plan_empty_gripper",
                        "skill_planning",
                        "没有确认持有该物体",
                    )
                site = op.placement_target
                target = ids.get(
                    op.destination_entity or (site.reference if site else None)
                )
                if target is None or target == item:
                    raise ValueError("placement_target_invalid")
                place = {"target": target}
                AtomicPlanValidator._check_placement_relation(site)
                side = AtomicPlanValidator._placement_direction(site)
                if side:
                    distance = PLACEMENT_EDGE_OFFSET_M
                    if site.offset:
                        from ..scene.placement_offset import control_landing

                        side, distance = control_landing(
                            site, scene, assets, item, target
                        )
                    place.update(relation=side, distance_m=distance)
                if held == item:
                    name, params = Catalog.by_operation["release"].control, place
                else:
                    params = {"PickUp": pickup, "PlaceOn": place}
                held = None
            row = ControlTaskCommand(
                command_id=cid, arm="arm1", skill_name=name, parameters=params
            )
        rows.append(row)
        owners.append(
            dict(command_id=cid, operation_id=op.operation_id, operation_index=n)
        )
    if not rows:
        raise BrainError(
            "already_holding_target", "skill_planning", "已持有该物体，无需重复抓取。"
        )
    commands = AtomicCommandsFile(
        request_id=request_id,
        scene_id=scene.scene_id,
        scene_version=scene.scene_version,
        commands=rows,
    )
    return commands, PlanningTrace(
        "recipe",
        used_planner="recipe",
        normalized=commands,
        validation={
            "valid": True,
            "command_operation_map": owners,
            "catalog": Catalog.version,
            "already_held": skipped,
            "predicted_holding": held,
        },
    )


def preview_single_pour(pipeline, session, turn, scene, request_id):
    """The existing canonical vessel pair also represents a single-arm pour.

    This branch has no Commands type and no control adapter. Retain the whole
    operation batch or reject it, never export a dispatchable prefix.
    """
    from ..context_v3.manifest.members import check_cardinality
    from ..semantics.robot_language_binding import bind_confirmed_hands
    from .truth import verify_views
    from .vision import compile_preview

    intent = turn.task_intent
    if intent.arm_usage == "both_required" or any(
        op.arm in {"left", "right"} for op in intent.operations
    ):
        raise ValueError("single_arm_role_conflict")
    if session.sync_state != "synchronized" or session.pending_execution_request:
        raise ValueError("robot_runtime_state_unknown")
    held = session.holding_object
    intent = bind_confirmed_hands(
        intent,
        scene,
        arm_states=session.arm_states,
        held=held,
        by_arm=session.holding_by_arm,
        assets=pipeline.assets,
        aliases=pipeline.aliases,
        held_roles=turn.held_roles,
        allow_pinned_hands=True,
    )
    bindings = getattr(session, "fusion_context", {}).get("ordered_bindings", {})
    grounded = pipeline.grounder.ground(
        intent, scene, bindings, prefer_auto_resolve=False, logical_task_id=request_id
    )
    check_cardinality(turn, grounded)
    verify_views(scene, intent, grounded)
    grounded = pipeline.expander.expand(grounded, scene)
    ids = {e.entity_id: e.scene_object_id for e in grounded.entities}
    ops = []
    for i, op in enumerate(grounded.operations, 1):
        name = (
            "Pour"
            if op.task_type == "pour_water"
            else Catalog.by_operation[op.task_type].name
        )
        skill = Catalog.by_name[name]
        if (
            skill.arms > 1
            or op.distance_m
            or (op.placement_target and op.placement_target.offset)
        ):
            raise ValueError("unsupported_preview_parameters")
        step = dict(step=i, arm="arm1", skill=name, item=ids[op.source or op.target])
        if "target" in skill.roles:
            step.update(target=ids[op.destination_entity])
        if name in {"PickAndPlace", "PlaceOn"}:
            site = op.placement_target
            AtomicPlanValidator._check_placement_relation(site)
            step.update(
                relation=AtomicPlanValidator._placement_direction(site)
                or ("inside" if site and site.kind == "container_interior" else "on")
            )
        ops.append(step)
    rows, _, predicted = compile_preview(
        dict(status="ready", skills=ops),
        [{"id": oid} for oid in ids.values()],
        1,
        {"arm1": held},
    )
    return dict(
        runtime_mode="sim_truth",
        executed=False,
        dispatchable=False,
        request_id=request_id,
        scene_id=scene.scene_id,
        scene_version=scene.scene_version,
        catalog=Catalog.version,
        task_skills=ops,
        commands=rows,
        predicted=predicted,
        reason="single_arm_pour_unsupported",
    )
