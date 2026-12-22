from ..contracts.task_intent import TaskType


def mechanism_owner(name):
    """Names understood by the simulation's whole-mechanism control contract.

    A wire entity ID is arbitrary (and can be re-keyed in a merged segment).
    It must never grant a door permission to operate without a handle.
    """
    from ..asset_name_normalization import canonical_name
    key = canonical_name(str(name or ""))
    return key if key in {"drawer", "cabinet", "microwave"} else None


def validate_operation_contract(operation):
    prefix = "task_semantic_invalid: "
    if operation.task_type in {TaskType.GRASP, TaskType.RELEASE, TaskType.PRESS, TaskType.LOCATE, TaskType.SEARCH} and not operation.target:
        raise ValueError(prefix + f"{operation.task_type.value} requires target")
    if operation.task_type.dual_recipe:
        if not operation.source or operation.arm == "single":
            raise ValueError(prefix + "cooperative task requires source and two arms")
        needs_destination = operation.task_type in {TaskType.PUT_TRANSMIT, TaskType.POUR_WATER}
        if bool(operation.destination) != needs_destination or operation.source == operation.destination:
            raise ValueError(prefix + "cooperative destination invalid")
        if operation.target and operation.task_type != TaskType.POUR_WATER:
            raise ValueError(prefix + "unexpected cooperative target")
        if operation.placement_target and (operation.task_type != TaskType.PUT_TRANSMIT
                or operation.placement_target.reference != operation.destination):
            raise ValueError(prefix + "cooperative placement target invalid")
    if operation.task_type == TaskType.MOVE:
        if not (operation.target or operation.source):
            raise ValueError(prefix + "move requires target or source")
        if not operation.motion_direction:
            raise ValueError(prefix + "move requires motion_direction")
        if (operation.distance_m is None) == (operation.motion_scale is None):
            raise ValueError(prefix + "move requires exactly one of distance_m or motion_scale")
    if operation.task_type == TaskType.PICK_AND_PLACE:
        if not operation.source or not operation.destination or not operation.placement_target:
            raise ValueError(prefix + "pick_and_place requires source, destination and placement_target")
        placement = operation.placement_target
        if not (placement.kind == "free_space" and placement.reference is None) and placement.reference != operation.destination:
            raise ValueError(prefix + "placement_target reference must match destination")
        if operation.source == operation.destination:
            raise ValueError(prefix + "source and destination must differ")
    if operation.task_type in {TaskType.OPEN, TaskType.CLOSE}:
        if operation.motion_direction is not None or operation.motion_scale is not None:
            raise ValueError(prefix + "open/close only accepts a linear stroke length")
    elif operation.task_type != TaskType.MOVE and any(v is not None for v in (operation.motion_direction, operation.distance_m, operation.motion_scale, operation.measurement)):
        raise ValueError(prefix + "motion parameters require move operation")
    if operation.task_type in {TaskType.OPEN, TaskType.CLOSE}:
        # The whole-object exception is checked with the declaring entity
        # in TaskIntent.validate_references, before any grounding/dispatch.
        if not operation.target:
            raise ValueError(prefix + f"{operation.task_type.value} requires target")
        if operation.reference and operation.target == operation.reference:
            raise ValueError(prefix + "open/close target and reference must differ")
