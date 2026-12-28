"""Compile trusted OLS scene presets. Browser supplies selectors, never commands."""
from dataclasses import dataclass
import json
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from ..adapters.ols_index import index_by_id
from ..contracts.commands_atomic import AtomicCommandsFile, ControlTaskCommand, canonical_atomic_commands
from ..contracts.run_report import BrainRunReport
from ..session.execution_checkpoint import for_dispatch
from .gateway import durable_json
from .protocol import digest


@dataclass(frozen=True)
class Preset:
    label: str
    commands: list[dict]
    source_digest: str
    owners: dict[str, str]


def _unique(pairs):
    mapping = dict(pairs)
    if len(mapping) != len(pairs):
        raise ValueError("quick_duplicate_key")
    return mapping


def _read(path, root):
    if not path.resolve().is_relative_to(root):
        raise ValueError("quick_path_invalid")
    try:
        data = json.loads(path.read_text(encoding="utf8"), object_pairs_hook=_unique)
    except OSError as exc:
        raise ValueError("quick_file_missing") from exc
    if not isinstance(data, dict):
        raise ValueError("quick_file_invalid")
    return data


def _identity(obj):
    ref = next((c["properties"] for c in obj["components"] if c["component_type"] == "MetadataRef"), {})
    return obj["object_name_in_scene"], ref.get("type"), ref.get("path")


def _targets(params):
    for key, value in params.items():
        if key in ("target", "source") and isinstance(value, int):
            yield value
        if isinstance(value, dict):
            yield from _targets(value)


def compile_group(tasks, ids, arms):
    """IDs are local to each option. Sequence options across arms as well."""
    rows, owners, barrier = [], {}, {}
    for key in ids:
        template = tasks.get(key)
        if not isinstance(template, dict) or set(template) != {"schema_version", "commands"} or template["schema_version"] != "2.0":
            raise ValueError("quick_template_invalid: " + key)
        batch = template["commands"]
        if not isinstance(batch, list) or not batch:
            raise ValueError("quick_empty_task: " + key)
        local, last = {}, {}
        for raw in batch:
            try:
                cmd = ControlTaskCommand.model_validate(raw).model_dump(mode="json", exclude_none=True)
            except ValidationError as exc:
                err = exc.errors()[0]
                raise ValueError(f"quick_command_unsupported: {key} {err['loc']} {err['type']}") from exc
            old = cmd["command_id"]
            if old in local or any(dep not in local for dep in cmd["depends_on"]):
                raise ValueError("quick_invalid_dependency: " + key)
            involved = ({cmd["pouring_arm"], cmd["receiving_arm"]} if cmd["skill_name"] == "Pour"
                        else {"arm1", "arm2"} if cmd["arm"] == "both" else {cmd["arm"]})
            if not involved <= arms:
                raise ValueError("quick_arm_invalid: " + key)
            deps = [local[dep] for dep in cmd["depends_on"]]
            deps.extend(cid for a, cid in barrier.items() if a not in involved)
            params = cmd["parameters"]
            for p in (params, params.get("PlaceOn", {})):
                if "return_to_pickup" in p:
                    ref = local.get(p["return_to_pickup"])
                    if not ref:
                        raise ValueError("quick_pickup_reference_invalid")
                    earlier = rows[int(ref)-1]
                    if (earlier["skill_name"] != "PickUp" or earlier["arm"] != cmd["arm"]
                            or earlier["parameters"]["target"] != p["target"]):
                        raise ValueError("quick_pickup_reference_invalid")
                    p["return_to_pickup"] = ref
            cid = str(len(rows)+1)
            local[old] = cid
            owners[cid] = key
            rows.append(dict(cmd, command_id=cid, depends_on=list(dict.fromkeys(deps))))
            last.update(dict.fromkeys(involved, cid))
        barrier.update(last)
    return rows, owners


def read_preset(asset_root, request):
    if not asset_root:
        raise ValueError("quick_local_ols_required")
    if not request.quickCommandIds or len(set(request.quickCommandIds)) != len(request.quickCommandIds):
        raise ValueError("invalid_quick_command_ids")
    live = request.scene if isinstance(request.scene, dict) else request.scene.raw_document()
    root = (Path(asset_root) / "scenes").resolve()
    sid = live["scene_id"]
    stem = index_by_id(_read(root / "scene_index.json", root)).get(sid)
    if not stem or Path(stem).name != stem:
        raise ValueError("quick_preset_scene_required")
    folder = root / str(sid)
    source = _read(folder / (stem + ".json"), root)
    bundle = _read(folder / "quick_tasks.json", root)
    for k in ("scene_id", "scene_name", "scene_version"):
        if not source[k] == live.get(k) == bundle.get(k):
            raise ValueError("quick_scene_mismatch: " + k)
    labels = source.get("quick_commands", [])
    if not labels or live.get("quick_commands") != labels:
        raise ValueError("quick_options_changed")
    choices = {r["id"]: r for r in labels}
    if len(choices) != len(labels) or not set(request.quickCommandIds) <= choices.keys():
        raise ValueError("quick_unknown_id")
    if live.get("scene_config", {}).get("arms") != source["scene_config"]["arms"]:
        raise ValueError("quick_platform_mismatch")
    bindings = source["scene_config"]["arms"]
    arms = {x["arm_name"] for x in bindings}
    if arms not in ({"arm1"}, {"arm1","arm2"}) or len(arms) != len(bindings):
        raise ValueError("quick_platform_unsupported")
    if len(arms) == 2 and (len({a["object_id_in_scene"] for a in bindings}) != 2
                            or any(a["arm_in_robot"] != "arm1" for a in bindings)):
        raise ValueError("quick_dual_assembly_unsupported")
    rows, owners = compile_group(bundle["tasks"], request.quickCommandIds, arms)
    catalog = {o["object_id_in_scene"]: _identity(o) for o in source["objects"]}
    current = {o["object_id_in_scene"]: _identity(o) for o in live["objects"]}
    references = {i for c in rows for i in _targets(c["parameters"])}
    references.update(i for i, (_, kind, _) in catalog.items() if kind == "robot")
    if any(i not in catalog or current.get(i) != catalog[i] for i in references):
        raise ValueError("quick_object_mismatch")
    field = "command_en" if request.language == "en-US" else "command_zh"
    return Preset(" / ".join(choices[key][field] for key in request.quickCommandIds),
                  rows, digest(bundle), owners)


def validate_sequence(commands, held=None):
    """Reject conflicting task selections before dispatching any of them."""
    hands = dict(held or {})
    if "single" in hands:
        hands["arm1"] = hands.pop("single")
    for cmd in commands:
        arm = cmd.get("arm")
        skill, params = cmd["skill_name"], cmd["parameters"]
        if skill == "Pour":
            if (hands.get(cmd["pouring_arm"]) != params["source"]
                    or hands.get(cmd["receiving_arm"]) != params["target"]):
                raise ValueError("quick_pour_holding_mismatch")
        elif skill == "PlaceOn":
            if hands.get(arm) is None:
                raise ValueError("quick_gripper_empty")
            hands[arm] = None
        elif skill in {"Open", "Close", "PickUp", "PickAndPlace"}:
            target = params.get("PickUp", params)["target"]
            if hands.get(arm) is not None or target in hands.values():
                raise ValueError("quick_gripper_occupied")
            if skill == "PickUp":
                hands[arm] = target
            if skill == "PickAndPlace" and target == params["PlaceOn"]["target"]:
                raise ValueError("quick_same_source_and_destination")


def export_preset(service, session, request, preset):
    scene = session.require_scene()
    if digest(scene) != request.sceneDigest:
        raise ValueError("quick_scene_changed")
    if session.pending_execution_request or session.sync_state != "synchronized":
        raise ValueError("session_not_ready_for_dispatch")
    validate_sequence(preset.commands, session.mode_context()["confirmed_holding"])
    arms = scene.raw_document()["scene_config"]["arms"]
    context = (service.app.robot_assembly.execution_context(scene) if len(arms) == 1
               else dict(arm_usage="dual_arm", arms=arms))
    checkpoint = for_dispatch(session)
    if checkpoint is not None:
        context["execution_checkpoint"] = checkpoint
    rid = "quick-" + uuid4().hex
    commands = AtomicCommandsFile(request_id=rid, scene_id=scene.scene_id, scene_version=scene.scene_version,
                                  scene_digest=request.sceneDigest, runtime_context=context, commands=preset.commands)
    doc = canonical_atomic_commands(commands)
    path = service.output / request.sessionID / rid / "commands.json"
    path.parent.mkdir(parents=True, exist_ok=False)
    durable_json(path, doc)
    session.exported_commands[rid] = doc
    session.last_exported_request = session.last_request_id = rid
    return BrainRunReport(session_id=request.sessionID, request_id=rid, provider="ols_quick_tasks",
                          turn_kind="robot_task", turn_status="accepted", run_status="success",
                          delivery_status="commands_exported", response_language=request.language,
                          scene_source="session", scene_id=scene.scene_id, scene_version=scene.scene_version,
                          artifacts={"commands":str(path)}, metrics={"model_calls":[], "quick_tasks":{
                              "digest":preset.source_digest, "command_owners":preset.owners}})
