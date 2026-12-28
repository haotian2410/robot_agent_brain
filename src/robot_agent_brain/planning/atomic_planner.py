"""Assemble the control atomic-skill command document for a single-arm task.

The Brain no longer translates its semantic skills at the export boundary: this
module produces the control document directly, either from the deterministic
assembly graph or from the planning round that answers with it.
"""
from __future__ import annotations
from math import degrees, radians
from pathlib import Path
import re
from xml.etree import ElementTree
from ..perf_trace import timed

from ..contracts.commands_atomic import (DEFAULT_LINEAR_STROKE_M, ApproachParameters, AtomicCommand, AtomicCommandsFile,
                                         AtomicSkillName, ControlTaskCommand, LiftUpParameters,
                                         PickParameters, PullPushParameters, PutParameters, ReleaseParameters, RetreatParameters)
from ..contracts.grounded_task import GroundedTask
from ..contracts.scene import SceneConfig
from ..contracts.task_intent import TaskType
from ..errors import BrainError
from ..models.qwen_http import QwenProviderError
from ..scene.component_access import SceneIndex, measured_open
from .atomic_plan_validator import AtomicPlanValidator
from .context_builder import build_planner_context
from .skill_planner_router import PlanningTrace

# The control grammar has no perception-only step and no press, so a semantic
# move/locate/press turn cannot be mapped without inventing behaviour.  Drawer
# strokes can be: skill.md's 开关抽屉 graph is approach + pick + pull/push + release + retreat.
SUPPORTED_TASK_TYPES = frozenset({TaskType.GRASP, TaskType.RELEASE, TaskType.PICK_AND_PLACE,
                                  TaskType.OPEN, TaskType.CLOSE})
# The current control skill derives the push/pull frame from the calibrated
# grasp/tool pose. Brain must not emit the removed legacy `frame` field.


def expand_atomic_plan(task: GroundedTask, held_object=None) -> list[AtomicCommand]:
    """Deterministic assembly graph for the operations control can execute."""
    object_id = {entity.entity_id: entity.scene_object_id for entity in task.entities}
    commands: list[AtomicCommand] = []
    held = held_object

    def add(skill, parameters):
        commands.append(AtomicCommand(command_id=str(len(commands) + 1), skill_name=skill,
                                      parameters=parameters))

    def grasp(object_id_value):
        add(AtomicSkillName.APPROACH, ApproachParameters(target=object_id_value))
        add(AtomicSkillName.PICK, PickParameters(target=object_id_value))
        add(AtomicSkillName.LIFT_UP, LiftUpParameters())
        add(AtomicSkillName.RETREAT, RetreatParameters(target=object_id_value))

    def place(object_id_value):
        add(AtomicSkillName.APPROACH, ApproachParameters(target=object_id_value))
        add(AtomicSkillName.PUT, PutParameters(target=object_id_value))
        add(AtomicSkillName.RETREAT, RetreatParameters(target=object_id_value))

    def stroke(object_id_value, *, push, distance):
        add(AtomicSkillName.APPROACH, ApproachParameters(target=object_id_value))
        add(AtomicSkillName.PICK, PickParameters(target=object_id_value))
        add(AtomicSkillName.PUSH if push else AtomicSkillName.PULL, PullPushParameters(distance=distance))
        add(AtomicSkillName.RELEASE, ReleaseParameters(target=object_id_value))
        add(AtomicSkillName.RETREAT, RetreatParameters(target=object_id_value))

    for operation in task.operations:
        if operation.task_type == TaskType.PICK_AND_PLACE:
            source, destination = object_id[operation.source], object_id[operation.destination]
            if source != held:
                grasp(source)
                held = source
            place(destination)
            held = None
        elif operation.task_type == TaskType.GRASP:
            source = object_id[operation.target or operation.source]
            if source != held:
                grasp(source)
                held = source
        elif operation.task_type in {TaskType.OPEN, TaskType.CLOSE}:
            if held is not None:
                raise BrainError("atomic_plan_gripper_occupied", "skill_planning",
                                 "推拉之前夹爪必须为空，请先放下所持物体")
            grip = operation.reference if operation.reference in object_id else operation.target
            stroke(object_id[grip], push=operation.task_type is TaskType.CLOSE,
                   distance=operation.distance_m or DEFAULT_LINEAR_STROKE_M)
            held = None
        else:
            destination = object_id.get(operation.reference or "")
            if held is None or destination is None:
                raise BrainError("atomic_capability_unsupported", "skill_planning",
                                 "release 需要已夹持的物体和一个明确的放置参照")
            place(destination)
            held = None
    return commands


def _select_drawer_layer(joints, instruction):
    """Resolve vertically stacked drawers sharing the cabinet's reference frame."""
    if not all(j.get("type") == "prismatic" and "drawer" in j.find("child").get("link").casefold()
               and j.find("parent") is not None for j in joints):
        return joints
    if len({j.find("parent").get("link") for j in joints}) != 1:
        return joints
    heights = [float(j.find("origin").get("xyz", "0 0 0").split()[2])
               if j.find("origin") is not None else 0. for j in joints]
    ordered = sorted(zip(heights, joints), key=lambda item: -item[0])
    if any(a[0] - b[0] < .001 for a, b in zip(ordered, ordered[1:])):
        return joints

    if isinstance(instruction, int):
        return [ordered[instruction-1][1]] if 1 <= instruction <= len(ordered) else []
    text = instruction.casefold()
    ranks = set()
    for rank, label in ((0, r"(?:最上(?:面|层)?|上层|顶层|上面)"),
                        (len(ordered) - 1, r"(?:最下(?:面|层)?|下层|底层|下面)")):
        if re.search(rf"{label}(?:的)?抽屉|抽屉(?:的)?{label}|{label}(?=$|[，。！？,!?])", text):
            ranks.add(rank)
    if re.search(r"\b(?:top|upper)\s+drawer\b", text):
        ranks.add(0)
    if re.search(r"\b(?:bottom|lower)\s+drawer\b", text):
        ranks.add(len(ordered) - 1)
    for number in re.findall(r"第\s*([一二两三四五六七八九十\d]+)\s*(?:层|个)(?:的)?抽屉", text):
        digits = "一二三四五六七八九十"
        if not number.isdecimal() and len(number) != 1:
            return joints
        ranks.add(int(number) - 1 if number.isdecimal() else digits.index(number.replace("两", "二")))
    if re.search(r"(?:中层|中间)(?:的)?抽屉", text):
        if len(ordered) % 2 == 0:
            return joints
        ranks.add(len(ordered) // 2)
    for number in re.findall(r"(?:drawer[_ -]?|抽屉\s*|(?=0\d+\s*号抽屉))(\d+)", text):
        matching = [i for i, (_, joint) in enumerate(ordered)
                    if re.search(rf"drawer[_-]?0*{int(number)}$", joint.find("child").get("link"), re.I)]
        if len(matching) != 1:
            return joints
        ranks.add(matching[0])
    if len(ranks) > 1:
        return joints
    rank = next(iter(ranks), 0)
    return [ordered[rank][1]] if 0 <= rank < len(ordered) else joints


def _handle_joint(target, index, assets, instruction):
    driver = index.robot_driver(target)
    if driver is None or driver.role != "passive" or assets is None:
        raise BrainError("handle_link_missing", "skill_planning", f"对象 {target} 缺少可解析的活动关节")
    asset = assets.resolve(index.metadata_ref(target), asset_type="model")
    try:
        model = ElementTree.parse(Path(asset.metadata_path).with_suffix(".urdf"))
    except (OSError, TypeError, ElementTree.ParseError) as exc:
        raise BrainError("handle_link_missing", "skill_planning", f"无法读取对象 {target} 的模型关节") from exc
    joints = [j for j in model.findall("joint") if j.get("name") in driver.joint_sequence
              and j.get("type") in {"revolute", "prismatic"} and j.find("child") is not None
              and j.find("child").get("link")]
    if isinstance(instruction, int):
        joints = _select_drawer_layer(joints, instruction) if len(joints) > 1 else (joints if instruction == 1 else [])
    elif len(joints) > 1:
        named = [j for j in joints if j.find("child").get("link").casefold() in instruction.casefold()]
        if len(named) == 1:
            joints = named
        elif not named:
            joints = _select_drawer_layer(joints, instruction)
    if len(joints) != 1:
        options = ", ".join(j.find("child").get("link") for j in joints)
        raise BrainError("handle_link_unresolved", "skill_planning", f"对象 {target} 无法唯一确定活动部件：{options}")
    return driver, joints[0]


def resolve_access_goals(task, scene, assets, *, structured=False):
    """Satisfy an access prerequisite only after binding to the actual joint.

    Never insert an action, remove a standalone command or infer state from
    a past plan. A preceding operation on this joint shadows the input only
    within this segment. Dependencies retain their original operation IDs.
    """
    ids = {e.entity_id: e.scene_object_id for e in task.entities}
    index = SceneIndex(scene)
    remaining, bypassed, audit, predicted = [], {}, [], {}
    for i, op in enumerate(task.operations):
        if bypassed:
            deps = [x for dep in op.depends_on for x in bypassed.get(dep, [dep])]
            op = op.model_copy(update={"depends_on": list(dict.fromkeys(deps))})
        following = task.operations[i+1] if i+1 < len(task.operations) else None
        if op.task_type in {TaskType.OPEN, TaskType.CLOSE} and following:
            target = ids[op.reference or op.target]
            driver, joint = _handle_joint(target, index, assets, (op.mechanism_layer or "") if structured else task.instruction)
            name = joint.get("name")
            key = (target, name)
            reading = (driver.now_joint_positions_rad or {}).get(name)
            opened = measured_open(reading, (driver.joint_limits or {}).get(name))
            if (op.task_type == TaskType.OPEN and op.distance_m is None
                    and following.task_type == TaskType.PICK_AND_PLACE
                    and ids.get(following.destination) == target and following.placement_target
                    and following.placement_target.kind == "container_interior"
                    and predicted.get(key, opened) is True):
                audit.append({"operation_id": op.operation_id, "object_id": target, "joint": name,
                              "basis": "preceding_open" if key in predicted else "observed",
                              "current": reading})
                bypassed[op.operation_id] = op.depends_on
                continue
            predicted[key] = op.task_type == TaskType.OPEN
        remaining.append(op)
    return (task.model_copy(update={"operations": remaining}) if audit else task), audit


def _handle_command(rows, operation, target, index, assets, instruction, predicted):
    opening = operation.task_type == TaskType.OPEN
    stroke = "pull" if opening else "push"
    kinds = [row.skill_name.value for row in rows]
    if (kinds not in (["approach", "pick", stroke, "release", "retreat"],
                      ["approach", "pick", stroke, "retreat"])
            or any(getattr(row.parameters, "target", target) != target for row in rows)):
        raise BrainError("handle_plan_invalid", "skill_planning", "开合动作必须绑定同一机构的把手")
    return handle_skill(rows[0].command_id, operation, target, index, assets, instruction, predicted,
                        rows[1].parameters.hold_force, rows[2].parameters.model_dump(exclude_none=True))


def handle_skill(cid, operation, target, index, assets, instruction, predicted, hold_force, travel):
    opening = operation.task_type == TaskType.OPEN
    driver, joint = _handle_joint(target, index, assets, instruction)
    name, link = joint.get("name"), joint.find("child").get("link")
    params = dict(target=target, link=link, hold_force=hold_force)
    if joint.get("type") == "prismatic":
        params.update(travel)
    else:
        if operation.distance_m is not None:
            raise BrainError("handle_travel_invalid", "skill_planning", "铰链门需要角度行程，无法直接使用直线距离")
        limits = (driver.joint_limits or {}).get(name)
        if limits is None:
            limit = joint.find("limit")
            if limit is None or not all(k in limit.attrib for k in ("lower", "upper")):
                raise BrainError("handle_limits_missing", "skill_planning", f"铰链 {name} 缺少行程范围")
            limits = float(limit.get("lower")), float(limit.get("upper"))
        # Use the control example's nominal opening stroke, bounded by the
        # actual hinge range. The state in a later operation includes earlier strokes.
        closed = min(max(0., limits[0]), limits[1])
        opened = max(limits, key=lambda q: abs(q - closed))
        sign = 1 if opened > closed else -1
        nominal = min(abs(opened - closed), radians(80))
        current = predicted.get((target, name), (driver.now_joint_positions_rad or {}).get(name))
        if current is None:
            current = closed if opening else closed + sign * nominal
        end = closed
        if opening:
            remaining = max(0., sign * (opened - current))
            end = current + sign * min(nominal, remaining)
        if abs(end - current) < 1e-6:
            raise BrainError("handle_at_limit", "skill_planning", f"铰链 {name} 已在目标位置")
        params["angle_deg"] = degrees(end - current)
        predicted[target, name] = end
    return ControlTaskCommand(command_id=cid, arm="arm1",
                              skill_name="Open" if opening else "Close", parameters=params)


def compose_task_skills(envelope, mapping, scene, task, assets):
    """Compose standard validated operations, preserving explicit intermediate motions."""
    from itertools import groupby
    bindings = (scene.raw_document().get("scene_config") or {}).get("arms", [])
    if len(bindings) != 1 or bindings[0].get("arm_name") != "arm1":
        return envelope, mapping
    exported, owners = [], []
    operations = {op.operation_id: op for op in task.operations}
    entities = {entity.entity_id: entity.scene_object_id for entity in task.entities}
    index, predicted = SceneIndex(scene), {}
    for op_id, group in groupby(zip(envelope.commands, mapping), key=lambda pair: pair[1]["operation_id"]):
        items = list(group)
        rows = [c for c, _ in items]
        kinds = [c.skill_name.value for c in rows]
        pick = ["approach", "pick", "lift_up"]
        place = ["approach", "put", "retreat"]
        # Only collapse approach/retreat when the draft supplied no custom
        # path, search bounds or axis. Leave every other graph intact.
        standard = all(set(c.parameters.model_dump(exclude_none=True)) == {"target"}
                       for c in rows if c.skill_name in {"approach", "retreat"})
        pickup_end = 4 if kinds[:4] == pick + ["retreat"] else 3
        pickup = kinds[:3] == pick
        placement = kinds[pickup_end:] == place if pickup else kinds == place
        op = operations[op_id]
        if op.task_type in {TaskType.OPEN, TaskType.CLOSE}:
            target = entities[op.reference or op.target]
            rows = [_handle_command(rows, op, target, index, assets, task.instruction, predicted)]
        elif standard and ((pickup and (len(kinds) == pickup_end or placement)) or (not pickup and placement)):
            params = {}
            if pickup:
                params["PickUp"] = rows[1].parameters.model_dump(exclude_none=True)
                if rows[2].parameters.distance is not None:
                    params["PickUp"]["distance"] = rows[2].parameters.distance
            if placement:
                params["PlaceOn"] = rows[-2].parameters.model_dump(exclude_none=True)
            skill = "PickAndPlace" if len(params) == 2 else next(iter(params))
            # PickUp ends at lift. A separately requested retreat is preserved
            # for a standalone grasp.
            rows = [ControlTaskCommand(command_id=rows[0].command_id, arm="arm1", skill_name=skill,
                                       parameters=params if len(params) == 2 else params[skill])]
            if pickup and not placement and pickup_end == 4:
                rows.append(items[3][0])
        for row in rows:
            cid = str(len(exported) + 1)
            exported.append(row.model_copy(update={"command_id": cid}))
            owners.append(dict(items[0][1], command_id=cid))
    return envelope.model_copy(update={"commands": exported}), owners


class AtomicPlanner:
    """Route a grounded task to the control dialect, deterministically or via Qwen."""

    def __init__(self, *, mode: str, provider=None, assets=None):
        self.assets = assets
        if mode not in {"recipe", "qwen", "auto"}:
            raise ValueError("planner_mode_invalid")
        self.mode, self.provider = mode, provider
        self.last_trace: PlanningTrace | None = None

    @timed("planning.atomic", component="brain.planning")
    def plan(self, request_id: str, task: GroundedTask, scene: SceneConfig, *,
             held_object=None) -> AtomicCommandsFile:
        trace = self.last_trace = PlanningTrace(self.mode)
        try:
            unsupported = [op.task_type.value for op in task.operations
                           if op.task_type not in SUPPORTED_TASK_TYPES]
            if unsupported:
                # Reject before any model call: the control grammar cannot
                # express these, and a stretched mapping would report success
                # for an action the robot never performed.
                raise BrainError("atomic_capability_unsupported", "skill_planning",
                                 "控制端原子技能无法表达: " + ",".join(sorted(set(unsupported))))
            # A property of the requested endpoint, independent of the draft.
            # Surface contract errors before they can become Qwen failures.
            from ..scene.placement_offset import require_native_landing_basis
            for op in task.operations:
                require_native_landing_basis(op.placement_target)
            if self.mode == "qwen":
                commands = self._plan_with_model(request_id, task, scene, trace, held_object)
            else:
                trace.used_planner = "recipe"
                commands = self._envelope(request_id, scene, expand_atomic_plan(task, held_object))
                # The guard is the contract, not a model-output audit, and it is
                # also what puts a requested side offset onto the export.
                validator = AtomicPlanValidator(self.assets)
                commands = validator.validate(commands, task, scene, held_object=held_object)
                trace.validation = {"command_operation_map": validator.command_operation_map}
            commands, owners = compose_task_skills(commands, trace.validation["command_operation_map"], scene,
                                                  task, self.assets)
            trace.validation["command_operation_map"] = owners
            trace.normalized = commands
            trace.validation = {**(trace.validation or {}), "valid": True, "scope": "atomic_assembly"}
            return commands
        except Exception as exc:
            trace.validation = {**(trace.validation or {}), "valid": False, "error": f"{type(exc).__name__}: {exc}"}
            if isinstance(exc, BrainError):
                raise
            # A model-output failure keeps its precise code so the UI can point at
            # the offending command; only transport problems degrade to the
            # generic planning failure.
            if isinstance(exc, QwenProviderError) and exc.code != "provider_error":
                code = exc.code
            else:
                code = "skill_planning_failed"
            raise BrainError(code, "skill_planning",
                             f"{type(exc).__name__}: {exc}") from exc

    def _plan_with_model(self, request_id, task, scene, trace, held_object):
        if self.provider is None or not hasattr(self.provider, "plan_atomic"):
            raise BrainError("skill_planning_provider_missing", "skill_planning",
                             "Provider has no atomic planning interface")
        trace.used_planner = "qwen"
        trace.context = build_planner_context(task, held_object, scene=scene)
        validator = AtomicPlanValidator(self.assets)
        calls = getattr(self.provider, "calls", [])

        def finalize(draft_commands):
            # command_id only labels the array for reporting; the Brain owns the
            # sequential numbering so feedback rows always match the export.
            ordered = [command.model_copy(update={"command_id": str(index)})
                       for index, command in enumerate(draft_commands, 1)]
            return self._envelope(request_id, scene, ordered)

        # Keep the normalized document and its operation map together. A
        # provider may bypass the callback or change the returned draft. Only
        # reuse a validated document for exactly the same command sequence.
        validated = None

        def validate(draft):
            nonlocal validated
            validated = None
            submitted = draft.model_dump(mode="json")
            commands = validator.validate(finalize(draft.commands), task, scene, held_object=held_object)
            validated = submitted, commands

        before = len(calls)
        # Count the attempt that is about to happen, so a timeout still reports
        # the call it made instead of pretending the stage never ran.
        trace.model_calls = 1
        try:
            draft = self.provider.plan_atomic(trace.context, validate=validate)
        except QwenProviderError as exc:
            trace.model_calls = max(len(calls) - before, 1)
            # Qwen occasionally emits a structurally inconsistent graph for a
            # multi-object pick/place (most commonly a second retreat for the
            # source object after the destination put).  Do not edit that
            # model output in place.  For this narrowly defined graph error,
            # rebuild the already-grounded operations through the deterministic
            # recipe, then run the same validator before exporting.  This keeps
            # object bindings and placement semantics owned by Brain and makes
            # the fallback auditable in the planning trace.
            if not (exc.code == "atomic_plan_retreat_without_interaction"
                    or "atomic_plan_retreat_without_interaction" in str(exc)):
                raise
            trace.validation = {"attempted_planner": "qwen", "model_attempts": trace.model_calls,
                                "fallback": "recipe_after_atomic_plan_retreat_without_interaction",
                                "fallback_reason": str(exc)}
            commands = self._envelope(request_id, scene, expand_atomic_plan(task, held_object))
            commands = validator.validate(commands, task, scene, held_object=held_object)
            trace.used_planner = "recipe"
            trace.validation["command_operation_map"] = validator.command_operation_map
            return commands
        trace.model_calls = max(len(calls) - before, 1)
        trace.raw_output = getattr(self.provider, "last_raw_values", {}).get(
            "skill_planning", draft.model_dump(mode="json"))
        if validated is None or validated[0] != draft.model_dump(mode="json"):
            validate(draft)
        commands = validated[1]
        trace.validation = {"command_operation_map": validator.command_operation_map}
        return commands

    @staticmethod
    def _envelope(request_id, scene, commands):
        return AtomicCommandsFile(request_id=request_id, scene_id=scene.scene_id,
                                  scene_version=scene.scene_version, commands=commands)
