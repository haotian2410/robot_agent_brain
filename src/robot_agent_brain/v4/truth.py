"""Compact sim projection. A model-visible alias never authorizes an instance."""

import re
from copy import deepcopy

from jsonschema import Draft202012Validator

from ..scene.component_access import SceneIndex, measured_open
from ..semantic_context import VISUAL
from .catalog import TaskSkillCatalog as Catalog


def scene_arm_count(scene):
    """Older editor scenes can have RobotDriver roots but no scene_config."""
    if scene is None:
        return 1
    cfg = scene.raw_document().get("scene_config") or {}
    return cfg.get(
        "arm_count", len(cfg.get("arms") or []) or len(SceneIndex(scene).arm_root_ids())
    )


class SimulationTruthProvider:
    def __init__(self, scene):
        self.scene = scene

    def evidence(self, variant, held=None):
        scene = self.scene
        hands = {}
        if scene and held:
            index = SceneIndex(scene)
            for arm, oid in held.items():
                hands[arm] = (
                    None if oid is None else index.object(oid).object_name_in_scene
                )
        data = {
            "arms": scene_arm_count(scene),
            "hands": hands,
        }
        if variant == "A" or scene is None:
            return data
        if variant != "B":
            raise ValueError("invalid_truth_variant")
        table = data["objects"] = {}
        index = SceneIndex(scene)
        for obj in scene.objects:
            oid = obj.object_id_in_scene
            if index.metadata_type(oid) != "model":
                continue
            sem, transform = index.semantic(oid), index.transform(oid)
            row = {
                "name": getattr(sem, "semantic_name", None) or obj.object_name_in_scene,
                "category": getattr(sem, "category", None),
            }
            if transform and transform.parent is None:
                row["xy"] = [round(v, 4) for v in transform.position[:2]]
            for component in obj.components:
                props = component.properties
                override = props.get("forceOverrideColor")
                if isinstance(override, str) and override.startswith("#"):
                    row["color"] = override
                elif override and props.get("color") is not None:
                    row["color"] = props["color"]
            if row["category"] == "surface":
                row["support"] = "surface"
            driver = index.robot_driver(oid)
            if driver and driver.role == "passive":
                row["open"] = [
                    measured_open(
                        (driver.now_joint_positions_rad or {}).get(j),
                        (driver.joint_limits or {}).get(j),
                    )
                    for j in driver.joint_sequence
                ]
            table[f"v{len(table) + 1}"] = row
        return data


def project(prompt, payload, schema, facts, *, visual=False):
    """Change only operation vocabulary. Preserve all role/quantity grammars."""
    schema = deepcopy(schema)
    table = facts.get("objects", {})
    mapping = {s.operation: s.name for s in Catalog.entries}
    if facts["arms"] == 1:
        mapping["pour_water"] = "Pour"
        prompt = prompt.replace(
            "双臂协作时，共同实现一次倾倒是一个 pour_water 目标，包含两手各拿容器的准备。",
            "单臂倾倒是一个 pour_water 目标，目标容器保持静置。",
        )
    prompt = prompt.replace(
        "实例、层数、开合状态留给后续绑定核对", "层数用layer表达，已确认打开时复用开口"
    )
    for branch in list(schema["$defs"]["RobotOperationWire"]["anyOf"]):
        field = branch["properties"]["op"]
        choices = field.get("enum", [field.get("const")])
        names = [mapping.get(key, key) for key in choices]
        if "enum" in field:
            field["enum"] = names
        else:
            field["const"] = names[0]
        if visual and "PickAndPlace" in names:
            branch["properties"]["visual_target"] = visual_schema()
        if "enum" not in field:
            continue
        # Isolate parameter grammars even when the legacy wire groups
        # unrelated operations in a single union branch.
        branches = schema["$defs"]["RobotOperationWire"]["anyOf"]
        branches.remove(branch)
        for subset in (
            {"Open", "Close"},
            {"PlaceOn"},
            set(names) - {"Open", "Close", "PlaceOn"},
        ):
            selected = [name for name in names if name in subset]
            if not selected:
                continue
            variant = deepcopy(branch)
            props = variant["properties"]
            props["op"]["enum"] = selected
            if visual and any(n in selected for n in ("PlaceOn", "PickAndPlace")):
                props["visual_target"] = visual_schema()
            if "PlaceOn" in selected:
                variant["required"] = list(
                    dict.fromkeys([*variant["required"], "t", "ds"])
                )
            elif subset == {"Open", "Close"}:
                props["layer"] = {"type": "integer", "minimum": 1}
            branches.append(variant)
    if table:
        schema["$defs"]["TaskEntityWire"]["properties"]["view"] = {
            "type": "string",
            "enum": list(table),
        }
    prompt = re.sub(
        r"\b(" + "|".join(mapping) + r")\b", lambda m: mapping[m[0]], prompt
    )
    prompt = prompt.replace("不输出技能指令、硬件参数", "不输出底层动作、硬件参数")
    prompt += (
        "\n每项 op 直接选择任务技能，保留全部角色和来源步骤，机构层号 layer 从上到下从1计。PlaceOn 的 t 是已持有的物体，ds 是放置目标。\n"
        + Catalog.describe(facts["arms"], compact=True)
    )
    if visual:
        prompt += "\n单物体或多物体放到多层、格位、边角、指定空位等不能仅用方向或容器表达的位置时，PickAndPlace或PlaceOn保留目的地并加visual_target，"+(
            "含group_id、description和用户明确要求的layer。未指定层时选可见空位。"
            if VISUAL.get() is None else "仅含group_id和原句要求description。具体位置由视觉选点决定。"
        )+"普通关系禁止加此字段。"
    if payload.get("step_references") or facts.get("step_roles"):
        prompt += (
            "\n已绑定引用只说明对象身份，不表示已抓起。仅当 hands 确认该手持有源物，"
            "或本段之前的技能已让该手持有它，才能用 PlaceOn。"
            "从现场搬运尚未持有的对象到指定目标用 PickAndPlace。"
        )
    if facts.get("step_roles"):
        prompt += "\nstep_roles 按 si 限定该步骤的角色引用和补充名称。"
    if table:
        prompt += (
            "\nobjects 是候选事实。唯一明确的实例可用 view 引用局部编号，仍须保留原始类别、数量和选择条件。"
            "不能用 view 消除用户的歧义。整组使用集合语义，不漏选。"
        )
    return prompt, {**payload, "observation": facts}, schema


def visual_schema():
    from .vision import NUMBER, TEXT, obj

    return obj(
        dict(group_id={**TEXT, "maxLength": 80}, description=TEXT,
             **({"layer": NUMBER} if VISUAL.get() is None else {})),
        "group_id",
        "description",
    )


def restore(raw, schema, facts, *, visual_targets=None):
    Draft202012Validator(schema).validate(raw)
    raw = deepcopy(raw)
    layers, views = {}, {}
    for n, op in enumerate(raw.get("o", ()), 1):
        skill = Catalog.by_name.get(op["op"])
        if skill:
            op["op"] = "pour_water" if skill.name == "Pour" else skill.operation
        if "visual_target" in op:
            if visual_targets is None or op["op"] not in ("pick_and_place", "release"):
                raise ValueError("visual_operation_invalid")
            visual_targets[n] = op.pop("visual_target")
        if "layer" in op:
            if op["op"] not in ("open", "close"):
                raise ValueError("unexpected_mechanism_layer")
            layers[f"op-{n}"] = op.pop("layer")
    for entity in raw.get("e", ()):
        if "view" in entity:
            views[entity["id"]] = list(facts["objects"]).index(entity.pop("view"))
    return raw, layers, views


def verify_views(scene, intent, grounded):
    index = SceneIndex(scene)
    ids = [
        o.object_id_in_scene
        for o in scene.objects
        if index.metadata_type(o.object_id_in_scene) == "model"
    ]
    bound = {e.entity_id: e.scene_object_ids for e in grounded.entities}
    for entity in intent.entities:
        if entity.view_index is None:
            continue
        if entity.view_index >= len(ids) or ids[entity.view_index] not in bound.get(
            entity.entity_id, []
        ):
            raise ValueError("view_binding_conflict")
