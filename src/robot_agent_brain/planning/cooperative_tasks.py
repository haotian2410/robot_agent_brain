"""Lower negotiated cooperative goals into a single per-arm Commands 4.1 DAG."""
from dataclasses import dataclass, field
from pathlib import Path
from hashlib import sha256

from pydantic import BaseModel, ConfigDict
from ..contracts.task_recipes import CooperationFacts, validate_recipes
from ..web.protocol import digest
from .arm_assignment_resolver import resolve_arms
from .dual_arm_sequence import build_commands_sequence
from .dual_v4_planner import plan_v4
from .skill_planner_router import PlanningTrace


class RecipeSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipes: list[str]


def load_facts(path, *, request_id, scene_digest, profile, revision, contract):
    if path is None:
        return None
    path = Path(path)
    if path.is_dir():
        # A shared service can receive concurrent requests from different sessions.
        path = path / (sha256(request_id.encode("utf-8")).hexdigest() + ".json")
    try:
        facts = CooperationFacts.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    expected = (request_id, scene_digest, profile.setup.profile_id, revision, contract.revision)
    if (facts.request_id, facts.scene_digest, facts.profile_id,
            facts.robot_setup_revision, facts.skill_contract_revision) != expected:
        return None
    return facts


@dataclass
class BoundOperation:
    operation_id: str
    arm: str
    depends_on: list[str]


@dataclass
class Expansion:
    operations: list[BoundOperation] = field(default_factory=list)
    steps: dict = field(default_factory=dict)
    paths: dict = field(default_factory=dict)
    exits: dict = field(default_factory=dict)

    def add(self, operation_id, arm, dependencies, steps, path):
        if operation_id in self.steps:
            raise ValueError("task_recipe_operation_id_collision: " + operation_id)
        self.operations.append(BoundOperation(operation_id, arm, dependencies))
        self.steps[operation_id] = steps
        self.paths[operation_id] = path


def automatic_transfers(op, facts, bindings, preferred_arm, held):
    """An observation can change only the particular pick/put it evaluated."""
    if facts is None or op.task_type not in {"grasp", "release", "pick_and_place"}:
        return {}
    obj = bindings[op.source or op.target]
    destination = bindings.get(op.destination_entity)
    actions = {}
    for row in facts.transfers:
        if row.operation_id != op.operation_id or row.object_id != obj or row.request_arm != preferred_arm:
            continue
        if row.action == "pick" and (op.task_type == "release" or held == obj):
            continue
        if row.action == "put" and op.task_type == "grasp":
            continue
        if row.target_id != (obj if row.action == "pick" else destination) or row.direct_reachable:
            continue
        if not row.assist_reachable or not row.both_reach_common_site or row.common_site != facts.common_site:
            raise ValueError("cooperation_transfer_unavailable: " + op.operation_id)
        actions[row.action] = row
    return actions


def _locked_role_arm(op, held, obj):
    if op.arm is not None:
        return op.arm
    if op.task_type in {"hold_transmit", "put_transmit", "release", "pick_and_place"}:
        owner = next((arm for arm, value in held.items() if value == obj), None)
        if owner is not None:
            return owner
    return None


def _recipes_for(op, transfers, holding_source, use_brain_graph=False):
    if op.task_type.dual_recipe:
        return [op.task_type.dual_recipe]
    if use_brain_graph and op.task_type in {"open", "close"}:
        return [op.task_type.value]
    if not transfers and not use_brain_graph:
        return []
    if op.task_type == "grasp":
        return ["PickTransmit" if "pick" in transfers else "PickUp"]
    if op.task_type == "release":
        return ["PutTransmit" if "put" in transfers else "PlaceOn"]
    first = [] if holding_source else ["PickTransmit" if "pick" in transfers else "PickUp"]
    return first + ["PutTransmit" if "put" in transfers else "PlaceOn"]


def _expand(name, arm, other, args, graphs, path):
    recipe = graphs.get(name)
    if recipe is None:
        raise ValueError("task_recipe_unregistered: " + name)
    for key in recipe.inputs:
        if args.get(key) is None:
            raise ValueError("task_recipe_binding_missing: " + name + "." + key)
    for index, call in enumerate(recipe.steps, 1):
        side = other if call.arm == "other" else arm
        parameters = {key: args[value[1:]] if isinstance(value, str) and value.startswith("$") else value
                      for key, value in call.arguments.items()}
        child_path = [*path, f"{index}.{call.skill}"]
        if call.skill in graphs:
            yield from _expand(call.skill, side, other, parameters, graphs, child_path)
        else:
            yield side, {"skill_name": call.skill, "parameters": parameters}, child_path


def _placement(op, bindings, contract, rows, destination, geometry=None):
    """Retain the terminal placement semantics even when a transfer is inserted."""
    if op.placement_target is None:
        return
    placement = op.placement_target.model_dump(exclude_none=True)
    if "reference" in placement:
        placement["reference"] = bindings[placement["reference"]]
    if placement.get("reference", destination) != destination:
        raise ValueError("task_recipe_destination_mismatch")
    if "put" in contract.skills and "relation" in contract.skills["put"].parameters_schema.get("properties", {}):
        from .atomic_plan_validator import AtomicPlanValidator, PLACEMENT_EDGE_OFFSET_M
        AtomicPlanValidator._check_placement_relation(op.placement_target)
        side = AtomicPlanValidator._placement_direction(op.placement_target)
        final = next(((side, step) for side, step, _ in reversed(rows) if step["skill_name"] == "put"), None)
        landing = final[1] if final else None
        if landing is None or landing["parameters"].get("target") != destination:
            raise ValueError("task_recipe_destination_mismatch")
        if side is not None:
            length = PLACEMENT_EDGE_OFFSET_M
            if op.placement_target.offset:
                from ..scene.placement_offset import control_landing
                scene, profile, assets = geometry
                side, length = control_landing(op.placement_target, scene, assets, bindings[op.source],
                    destination, profile.setup.arms[final[0]].robot_object_id)
                if "distance_m" not in contract.skills["put"].parameters_schema.get("properties", {}):
                    raise ValueError("control_operation_semantics_unexpressible: put.distance_m")
            landing["parameters"].update(relation=side, distance_m=length)
        return
    rule = contract.operation_semantics.get("pick_and_place")
    if rule is None:
        raise ValueError("control_operation_semantics_missing: pick_and_place")
    covered = set()
    # Only the final deposition concerns the user's destination. The earlier put
    # in a transfer is onto the common site and must not inherit its geometry.
    for _, step, _ in reversed(rows):
        skill = contract.skills[step["skill_name"]]
        if skill.holding_effect.action != "release":
            continue
        if not any(step["parameters"].get(k) == destination for k, role in skill.object_parameters.items()
                   if role == "destination_object_id"):
            raise ValueError("task_recipe_destination_mismatch")
        for key, path in rule.parameter_bindings.get(step["skill_name"], {}).items():
            if (op.placement_target.offset and path in {"placement_target", "placement_target.offset"}
                    and not contract.supports_offset_payload(step["skill_name"], key, path)):
                raise ValueError("control_operation_semantics_unexpressible: placement_target.offset")
            if path == "placement_target":
                step["parameters"][key] = placement
                covered.update(placement)
            elif path.startswith("placement_target.") and path.removeprefix("placement_target.") in placement:
                field = path.removeprefix("placement_target.")
                step["parameters"][key] = placement[field]
                covered.add(field)
        break
    if covered != set(placement):
        raise ValueError("control_operation_semantics_unexpressible: placement_target")


def _apply_effect(held, side, step, contract, *, receiving_handoff=False):
    effect = contract.skills[step["skill_name"]].holding_effect
    if effect is None:
        raise ValueError("task_recipe_holding_effect_missing: " + step["skill_name"])
    if effect.action == "acquire":
        if held[side] is not None:
            raise ValueError("task_recipe_gripper_occupied: " + side)
        value = step["parameters"].get(effect.object_parameter)
        if type(value) is not int:
            raise ValueError("task_recipe_holding_object_missing: " + step["skill_name"])
        if value in held.values() and not receiving_handoff:
            raise ValueError("task_recipe_object_held_by_other_arm")
        held[side] = value
    elif effect.action == "release":
        if held[side] is None:
            raise ValueError("task_recipe_empty_gripper: " + side)
        if step["skill_name"] == "release" and step["parameters"].get("target") != held[side]:
            raise ValueError("task_recipe_release_target_mismatch: " + side)
        held[side] = None


def _compile_parent(op, names, args, primary, contract, graphs, facts, held, dependencies, out, bindings, scene_ids, geometry=None):
    other = "right" if primary == "left" else "left"
    obj = args["object"]
    count = 0
    for name in names:
        if name in {"HoldTransmit", "PutTransmit", "PlaceOn"} and held[primary] != obj:
            raise ValueError("task_recipe_source_not_held: " + name)
        if name in {"PickTransmit", "PickUp", "PourWater"} and (obj in held.values() or held[primary] is not None):
            raise ValueError("task_recipe_invalid_initial_grasp: " + name)
        if name in {"PickTransmit", "PutTransmit", "HoldTransmit", "PourWater"} and held[other] is not None:
            raise ValueError("task_recipe_gripper_occupied: " + other)
        required = {"HoldTransmit": "confirmed_receiver_grasp", "PourWater": "stable_pour_receiver"}.get(name)
        if required and (facts is None or required not in facts.guarantees):
            raise ValueError("cooperation_guarantee_missing: " + required)
        if name in {"PickTransmit", "PutTransmit"} and args.get("common_site") == obj:
            raise ValueError("task_recipe_common_site_invalid")
        if name == "PutTransmit" and args.get("destination") == obj:
            raise ValueError("task_recipe_destination_mismatch: " + name)
        if name == "PutTransmit" and args.get("common_site") == args.get("destination"):
            raise ValueError("task_recipe_common_site_is_final_destination")
        rows = list(_expand(name, primary, other, args, graphs, [name]))
        if name in {"PlaceOn", "PutTransmit"}:
            _placement(op, bindings, contract, rows, args["destination"], geometry)
        poured = False
        deposits = []
        for side, step, path in rows:
            skill, params = step["skill_name"], step["parameters"]
            if skill in {"pull", "push"}:
                if name in {"open", "close"} and op.distance_m is not None:
                    params["distance"] = op.distance_m
                if held[side] != obj or contract.skills[skill].holding_effect.action != "preserve":
                    raise ValueError("task_recipe_stroke_requires_held_handle: " + side)
            if skill == "move_to" and params.get("target") == "home" and (facts is None or side not in facts.home_arms):
                raise ValueError("task_recipe_home_unavailable: " + side)
            for key in contract.skills[skill].object_parameters:
                if key in params:
                    value = params[key]
                    if skill == "move_to" and key == "target" and value == "home":
                        continue
                    if type(value) is not int or value not in scene_ids:
                        raise ValueError("task_recipe_scene_binding_invalid: " + key)
            if name == "HoldTransmit" and side == primary and contract.skills[skill].holding_effect.action == "release" and held[other] != obj:
                raise ValueError("task_recipe_receiver_grasp_required")
            registration = contract.skills[skill]
            objects = {role: params[key] for key, role in registration.object_parameters.items() if key in params}
            if registration.holding_effect.action == "release" and "destination_object_id" in objects:
                deposits.append((side, held[side], objects["destination_object_id"]))
            if name == "PourWater" and skill == "pour":
                if (side != primary or held[primary] != obj or held[other] != args["receiver"]
                        or objects.get("source_object_id") != obj
                        or objects.get("destination_object_id") != args["receiver"]):
                    raise ValueError("task_recipe_pour_roles_invalid")
                poured = True
            _apply_effect(held, side, step, contract, receiving_handoff=name == "HoldTransmit" and side == other)
            count += 1
            child = f"{op.operation_id}.s{count}"
            out.add(child, side, dependencies, [step], [op.operation_id, *path])
            dependencies = [child]
        expected_deposits = {
            "PickTransmit": [(other, obj, args.get("common_site"))],
            "PutTransmit": [(primary, obj, args.get("common_site")), (other, obj, args.get("destination"))],
            "PlaceOn": [(primary, obj, args.get("destination"))],
            "PourWater": [(other, args.get("receiver"), args.get("receiver_return")),
                          (primary, obj, args.get("source_return"))],
        }
        if deposits != expected_deposits.get(name, []):
            raise ValueError("task_recipe_destination_mismatch: " + name)
        if name == "PourWater" and not poured:
            raise ValueError("task_recipe_pour_step_missing")
        expected = {"open": (None, held[other]), "close": (None, held[other]),
                    "PickUp": (obj, held[other]), "PickTransmit": (obj, None),
                    "HoldTransmit": (None, obj), "PlaceOn": (None, held[other]),
                    "PutTransmit": (None, None), "PourWater": (None, None)}[name]
        if (held[primary], held[other]) != expected:
            raise ValueError("task_recipe_final_holding_invalid: " + name)
    out.exits[op.operation_id] = dependencies[0]


def _bind_arguments(op, bindings, facts, obj):
    dest = bindings.get(op.destination_entity)
    ref = bindings.get(op.reference)
    if op.task_type in {"open", "close"} and ref is not None:
        obj = ref
    args = {"object": obj, "destination": dest, "receiver": dest}
    if facts is not None:
        args.update(common_site=facts.common_site, handoff_site=facts.handoff_site, pour_site=facts.pour_site,
                    source_return=facts.return_sites.get(str(obj)), receiver_return=facts.return_sites.get(str(dest)))
    if op.task_type in {"pick_transmit", "put_transmit"} and ref is not None and ref != args.get("common_site"):
        raise ValueError("task_recipe_common_site_mismatch")
    if op.task_type == "hold_transmit" and ref is not None and ref != args.get("handoff_site"):
        raise ValueError("task_recipe_handoff_site_mismatch")
    if op.task_type == "pour_water":
        if op.target:
            args["source_return"] = bindings[op.target]
        if ref is not None:
            args["receiver_return"] = ref
        if obj == dest:
            raise ValueError("task_recipe_pour_roles_invalid")
    return args


def plan_dual_turn(*, task, scene, profile, revision, runtime, contract, request_id, arm_usage,
                   planner, recipe, capture, facts_path, graph_catalog):
    graphs = graph_catalog.graphs
    scene_digest = digest(scene)
    facts = load_facts(facts_path, request_id=request_id, scene_digest=scene_digest, profile=profile,
                       revision=revision, contract=contract) if graphs else None
    if set(runtime.arms) != {"left", "right"} or any(not a.state_known for a in runtime.arms.values()):
        raise ValueError("robot_runtime_state_unknown")
    held = {side: state.holding_object for side, state in runtime.arms.items()}
    bindings = {e.entity_id: e.scene_object_id for e in task.entities}
    cooperative = any(op.task_type.dual_recipe for op in task.operations)
    audit = []
    if not cooperative:
        # A single parent operation can engage both arms through a confirmed transfer.
        # Assign its principal role first, then check the two-arm requirement.
        transfer_candidate = len(task.operations) == 1 and facts is not None and bool(facts.transfers)
        if transfer_candidate:
            op = task.operations[0]
            locked = _locked_role_arm(op, held, bindings[op.source or op.target])
            task = task.model_copy(update={"operations": [op.model_copy(update={"arm": locked})]})
        task = resolve_arms(task, profile, arm_usage="unspecified" if transfer_candidate else arm_usage,
                            runtime=runtime, audit=audit, model_provider=planner.provider,
                            scene=scene, capture=capture, require_visual=planner.provider is not None)
        cooperative = any(automatic_transfers(op, facts, bindings, op.arm, held.get(op.arm)) for op in task.operations)
        if transfer_candidate and arm_usage == "both_required" and not cooperative:
            raise ValueError("capability_unsupported: both arms required")
    # Modern Control registers leaf parameters/effects; Brain owns composition.
    # Older deployments can still supply their negotiated operation dialect.
    graph_kinds = ({"grasp", "release", "pick_and_place", "open", "close"} - set(contract.operation_semantics)
                   if contract.expansion_level == "atomic" else set())
    cooperative = cooperative or any(op.task_type in graph_kinds for op in task.operations)
    ordinary_mode = planner.mode
    if ordinary_mode == "auto":
        ordinary_mode = "recipe" if recipe is not None else "qwen"
    mode = ("recipe" if planner.mode == "auto" else planner.mode) if cooperative else ordinary_mode
    trace = planner.last_trace = PlanningTrace(planner.mode, used_planner=mode)
    if not cooperative:
        commands = plan_v4(request_id=request_id, task=task, scene=scene, profile=profile, revision=revision,
                           runtime=runtime, skill_contract=contract, provider=planner.provider, recipe=recipe, trace=trace, assets=getattr(planner, "assets", None))
        return task, commands, trace, audit

    if (task.scene_id, task.scene_version) != (scene.scene_id, scene.scene_version):
        raise ValueError("command_export_scene_mismatch")
    if any(len(e.scene_object_ids) != 1 for e in task.entities):
        raise ValueError("commands_v4_requires_concrete_bindings")
    scene_ids = {obj.object_id_in_scene for obj in scene.objects}
    initial_objects = [obj for obj in held.values() if obj is not None]
    if not set(initial_objects) <= scene_ids or len(initial_objects) != len(set(initial_objects)):
        raise ValueError("robot_state_confirmation_holding_invalid")
    out = Expansion()
    selections = []
    parents = []
    for op in task.operations:
        obj = bindings[op.source or op.target]
        projected = runtime.model_copy(update={"arms": {
            side: state.model_copy(update={"holding_object": held[side]}) for side, state in runtime.arms.items()}})
        primary = _locked_role_arm(op, held, obj)
        standalone = task.model_copy(update={"operations": [
            op.model_copy(update={"depends_on": [], "arm": primary})]})
        if primary is None:
            standalone = resolve_arms(standalone, profile, runtime=projected, audit=audit,
                                      model_provider=planner.provider, scene=scene, capture=capture,
                                      require_visual=True)
            primary = standalone.operations[0].arm
        transfers = automatic_transfers(op, facts, bindings, primary, held.get(primary))
        names = _recipes_for(op, transfers, held.get(primary) == obj, op.task_type in graph_kinds)
        dependencies = [out.exits[dep] for dep in op.depends_on]
        if names:
            if primary not in {"left", "right"}:
                raise ValueError("task_recipe_arm_role_unresolved: " + op.operation_id)
            missing = next((name for name in names if name not in graphs), None)
            if missing:
                raise ValueError("task_recipe_unregistered: " + missing)
            if any(graphs[name].mode != ("dual" if name in
                    {"PickTransmit", "PutTransmit", "HoldTransmit", "PourWater"} else "single") for name in names):
                raise ValueError("task_recipe_mode_mismatch")
            validate_recipes(graphs, contract.skills, roots=names)
            args = _bind_arguments(op, bindings, facts, obj)
            if mode == "qwen":
                if planner.provider is None or not hasattr(planner.provider, "select_dual_recipes"):
                    raise ValueError("dual_recipe_qwen_planner_not_configured")
                choice = RecipeSelection.model_validate(planner.provider.select_dual_recipes(
                    instruction=task.instruction, operation=op, bindings=args, primary_arm=primary,
                    eligible_recipes=names))
                trace.model_calls += 1
                if choice.recipes != names:
                    raise ValueError("task_recipe_selection_invalid: " + op.operation_id)
            _compile_parent(op, names, args, primary, contract, graphs, facts, held, dependencies, out, bindings, scene_ids,
                            (scene, profile, getattr(planner, "assets", None)))
            selections.append({"operation_id": op.operation_id, "recipes": names, "bindings": args,
                               "reachability": [row.model_dump() for row in transfers.values()]})
            audit.append({"operation_id": op.operation_id, "primary": primary,
                          "other": "right" if primary == "left" else "left"})
            parents.append(op.model_copy(update={"arm": primary}))
        else:
            # Use the ordinary planner with the projected entry state. Join its
            # validated chain to the parent DAG only after restoring external edges.
            assigned = standalone.operations[0].arm
            if op.task_type == "release" and held[assigned] != obj:
                raise ValueError("task_recipe_source_not_held: " + op.operation_id)
            subtrace = PlanningTrace(planner.mode, used_planner=ordinary_mode)
            fragment = plan_v4(request_id=request_id, task=standalone, scene=scene, profile=profile, revision=revision,
                               runtime=projected, skill_contract=contract, provider=planner.provider, recipe=recipe,
                               trace=subtrace, assets=getattr(planner, "assets", None))
            trace.model_calls += subtrace.model_calls
            steps = [c.model_dump(include={"skill_name", "parameters"}) for c in fragment.commands]
            for step in steps:
                _apply_effect(held, assigned, step, contract)
            out.add(op.operation_id, assigned, dependencies, steps, [op.operation_id])
            out.exits[op.operation_id] = op.operation_id
            parents.append(op.model_copy(update={"arm": assigned}))

    commands = build_commands_sequence(operations=out.operations, skill_steps=out.steps, request_id=request_id,
        scene_id=scene.scene_id, scene_version=scene.scene_version, scene_digest=scene_digest,
        robot_setup_revision=revision, skill_contract_revision=contract.revision)
    contract.validate_commands(commands)
    trace.raw_output = selections
    trace.normalized = commands
    trace.validation = {"status": "validated", "command_operation_map": commands.command_operation_map(),
                        "skill_contract_revision": contract.revision,
                        "task_graph_revision": graph_catalog.revision, "recipe_paths": out.paths, "expected_holding": held}
    return task.model_copy(update={"operations": parents}), commands, trace, audit
