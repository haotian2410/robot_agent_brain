"""Isolated V4.11 context. Never install these adapters in a serving process."""

import re
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from unittest.mock import patch

import policy410
import protocol45
import runtime46
import slots410
from advisory411 import install_review
from jsonschema import Draft202012Validator
from points411 import PointPlanner
from stanza_slots import Abstain
from transfer import roles

from robot_agent_brain.v4 import layout, light, light_truth, placement, truth, vision

_request = light.parameters
_parameters = light.parameter_schema
_plan = vision.plan_schema
_normalize = light.normalize
_compile = vision.compile_preview
_layout = layout._schema
_turn = light_truth.as_turn
_ask = vision.ask
_project = truth.project
_visual = truth.visual_schema

# Distinguish a region on a support from placing NEXT to that support.
# Only mask ordinal spans for the single-item quantity guard. No ordinal is decoded.
_REGION = re.compile(
    roles._VISUAL.pattern + r"|[前后左右内外上下]沿|\b(?:ledge|border)\b"
)
_levels = roles._levels


def _quantity_only(clean, tokens):
    _levels(roles._LAYER.sub(lambda m: " " * len(m[0]), clean), tokens)


def _ground(self, task, phrase, tokens, objects, arms):
    if task != "PickAndPlace":
        return _original_ground(self, task, phrase, tokens, objects, arms)
    arm, masked = roles._arm_name(phrase, arms)
    nouns, idx = roles.extract(masked, tokens, objects)
    self.trace.update(mentions=[n.key for n in nouns])
    other = roles._complete_pair(masked, nouns)
    clean = roles._mask(masked, nouns)
    if other:
        clean = roles._mask(clean, [roles.Span(other.start(), other.end(), "other")])
    if (
        roles._UNSUPPORTED.search(clean)
        or roles._COMPLEX.search(clean)
        or roles._QUANT.search(clean)
        or any(t.dep in {"conj", "parataxis"} and t.pos == "VERB" for t in tokens)
    ):
        raise Abstain("complex_instruction")
    _quantity_only(clean, tokens)
    dst = roles.roles(masked, tokens, nouns)
    src = 1 - dst
    modifiers, rel = roles._selections(
        clean, tokens, nouns, roles._matches(clean, roles._SPATIAL), True
    )
    self.trace.update(
        modifiers=modifiers,
        source_index=src,
        destination_index=dst,
        candidates=[list(idx[n.key]) for n in nouns],
    )
    moving = roles._bind(idx[nouns[src].key], modifiers[src], None)
    choices = idx[nouns[dst].key]
    if other:
        if moving["id"] not in choices or dst != 1:
            raise Abstain("unresolved_peer")
        choices = {i: o for i, o in choices.items() if i != moving["id"]}
    dest = roles._bind(choices, modifiers[dst], None)
    if moving["id"] == dest["id"]:
        raise Abstain("same_instance")
    pair = {"s": moving["id"], "d": dest["id"], "arm": arm}
    if (
        _REGION.search(clean)
        or roles._LAYER.search(clean)
        or dest.get("support")
        in {"multiple_surfaces", "compartments", "region_required"}
    ):
        # A metric offset needs a calibrated relation. The legacy metric adapter
        # would otherwise try to read a directional slot from this point request.
        ledger = slots410.CURRENT.get()
        if slots410._ACTIVE.get() and ledger and ledger.metrics.metric.length:
            raise Abstain("unconfirmed_placement_offset")
        self.trace["relations"] = [r for r in rel if r not in {"inside", "on"}]
        return dict(pair, m="visual")
    self.trace["relations"] = rel
    directions = set(rel) - {"inside", "on"}
    choices = directions if len(directions) == 1 else set(rel)
    if len(choices) != 1:
        raise Abstain("relation_unresolved")
    return dict(pair, m="relation", r=next(iter(choices)))


_original_ground = roles.RoleSlots._ground


def request(text, task, objects, arms, model, version="P0"):
    body = _request(text, task, objects, arms, model, version)
    if task == "PickAndPlace":
        system = body["messages"][0]
        system["content"] = system["content"].replace(
            "机构 id 与层号相互独立，open 是从上到下的开合列表，用户指定层时必须单独输出 layer，从1开始。",
            "",
        )
    return body


def parameter_schema(task, arms):
    schema = _parameters(task, arms)
    for variant in schema["anyOf"]:
        props = variant["properties"]
        if props.get("m", {}).get("const") == "visual":
            for k in ("layer", "r"):
                props.pop(k)
            variant["required"].remove("r")
    return schema


def plan_schema(arms):
    schema = _plan(arms)
    variants = schema["anyOf"][1]["properties"]["skills"]["items"]["anyOf"]
    for ordinary in list(variants):
        props = ordinary["properties"]
        if "relation" not in props:
            continue
        for k in ("base_relation", "layer"):
            props.pop(k)
        point = deepcopy(ordinary)
        visual = point["properties"]
        visual.pop("distance_m")
        visual["relation"] = {"const": "visual_placement"}
        point["required"].extend(("group_id", "description"))
        # Choose the placement mode before committing to a particular target.
        # This keeps an individually detected subregion from forcing inside/on.
        for fields in (visual, props):
            target = fields.pop("target")
            tail = {
                k: fields.pop(k)
                for k in ("distance_m", "group_id", "description")
                if k in fields
            }
            fields.update(target=target, **tail)
        variants.insert(variants.index(ordinary), point)
        props["relation"] = {"enum": vision.RELATIONS[:-1]}
        props.pop("group_id")
        props.pop("description")
    return schema


def compile_preview(plan, objects, arms, hands=None):
    rows, groups, prediction = _compile(plan, objects, arms, hands)
    if groups:
        # An image coordinate must never substitute for opening a mechanism.
        access = dict(prediction["open_state"])
        for obj in objects:
            if obj["id"] in access:
                access[obj["id"]] = obj.get("open_state", "unknown")
            if obj.get("open"):
                access[obj["id"]] = "open" if obj["open"] == [True] else "unknown"
        for op in plan["skills"]:
            if op["skill"] in ("Open", "Close"):
                access[op["item"]] = "open" if op["skill"] == "Open" else "closed"
            if (
                op.get("relation") == "visual_placement"
                and access.get(op["target"], "open") != "open"
            ):
                raise ValueError("open_required")
    return rows, groups, prediction


def normalize(values, task, objects, arms, text):
    if not isinstance(values, dict) or values.get("m") != "visual":
        return _normalize(values, task, objects, arms, text)
    if (
        task not in (None, "PickAndPlace")
        or not Draft202012Validator(parameter_schema(task, arms)).is_valid(values)
        or not values["desc"].strip()
        or not text.strip()
    ):
        raise ValueError("invalid_visual_output")
    step = {
        "step": 1,
        "skill": "PickAndPlace",
        "item": values["s"],
        "target": values["d"],
        "arm": values.get("arm", "arm1"),
        "relation": "visual_placement",
        "group_id": "position-1",
        "description": text,
    }
    plan = {"status": "ready", "skills": [step]}
    compile_preview(plan, objects, arms)
    return plan


def as_turn(text, plan, objects, ids, arms):
    step = plan["skills"][0]
    if step.get("relation") != "visual_placement":
        return _turn(text, plan, objects, ids, arms)
    bound, entities = deepcopy(plan), []
    for field, role in (("item", "a"), ("target", "b")):
        i = step[field]
        obj = objects[i - 1]
        if obj["id"] != i:
            raise ValueError("bad_view_index")
        bound["skills"][0][field] = ids[i]
        entities.append(
            {
                "entity_id": role,
                "semantic_name": light_truth.canonical_name(obj["name"]),
                "category": "object",
                "view_index": i - 1,
            }
        )
    op = {
        "operation_id": "op-1",
        "task_type": "pick_and_place",
        "source": "a",
        "destination": "b",
        "placement_target": {"kind": "free_space", "reference": "b"},
        "visual_target": {"group_id": step["group_id"], "description": text},
    }
    if arms == 2:
        op["arm"] = {"arm1": "left", "arm2": "right"}[step["arm"]]
    return light_truth.BrainTurn(
        protocol_version="task_understanding.v3.1",
        status="accepted",
        turn_kind="robot_task",
        instruction=text,
        task_intent={"instruction": text, "entities": entities, "operations": [op]},
    ), bound


def _schema(ids, arms):
    schema = _layout(ids, arms)
    fields = schema["anyOf"][0]["properties"]["placements"]["items"]["properties"]
    for k in ("layer", "surface_bbox"):
        fields.pop(k)
    return schema


def visual_schema():
    schema = _visual()
    schema["properties"].pop("layer")
    return schema


def project(*args, **kwargs):
    prompt, data, schema = _project(*args, **kwargs)
    return (
        prompt.replace(
            "含group_id、description和用户明确要求的layer。未指定层时选可见空位。",
            "仅含group_id和原句要求description。具体位置由视觉选点决定。",
        ),
        data,
        schema,
    )


def ask(model, folder, stage, prompt, data, images, schema, retry=0):
    if stage == "observation_v8":
        schema = deepcopy(schema)
        schema["properties"]["objects"]["items"]["properties"].pop("surfaces")
        prompt = prompt.replace(
            "，surfaces列出实际可见承载区bbox_2d、已知层号layer，勿用整体框代替层板", ""
        )
        prompt += "\n放置目标有固定的内部分区或多个承载面时，用一个编号框住整个支撑物并注明 support 类型。固定分区留给后续选点，不单独编号。独立开合的机构仍按开合目标识别。"
    if stage == "task_skills":
        # The old prompt contained two conflicting definitions of visual placement.
        # Keep a single decision rule, including when a subregion was also numbered.
        head, anchor, tail = prompt.partition("单件放到多层")
        _, end, suffix = tail.partition("对于可见的物体集合")
        if not anchor or not end:
            raise ValueError("unknown_task_prompt_revision")
        prompt = (
            head
            + """放置任务先区分用户指定的是完整物体，还是物体上的某个位置。
1. 目标是整体物体的某个区域、分格、层面、边角或空位，或目标有多个可用承载面，或需要整体图案布局，统一填 relation=visual_placement。target 选择整体支撑物编号，description 照录放置要求，给出 group_id。即使局部区域在图里单独编号，它也只是位置提示。禁止将局部区域当成单独容器。具体位置由下一步看图决定。
2. 普通整件容器、单一表面或物体外部相对方位用 inside/on/left/right/front/behind。独立开合机构仍以该机构为目标。
"""
            + end
            + suffix
        )
        multi = [
            o["id"]
            for o in data["observation"]["objects"]
            if o.get("support")
            in {"compartments", "multiple_surfaces", "region_required"}
        ]
        if multi:
            data = dict(data, visual_support_ids=multi)
            prompt += "\nvisual_support_ids 是可承载多个区域的整体目标。放到其中任一区域的任务必须使用 visual_placement。"
    result = _ask(model, folder, stage, prompt, data, images, schema, retry)
    if stage == "task_skills":
        # Model group aliases are local to one plan. Export stable, bounded IDs.
        groups = {}
        for step in result.get("decision", result)["skills"]:
            if step.get("relation") == "visual_placement":
                step["group_id"] = groups.setdefault(
                    step["group_id"], f"position-{len(groups) + 1}"
                )
    return result


@contextmanager
def activate():
    with policy410.activate(), ExitStack() as scope:

        def install(module, name, value):
            scope.enter_context(patch.object(module, name, value))

        install_review(install, _REGION, _quantity_only)
        install(roles, "PROJECT", runtime46.B)
        install(roles.RoleSlots, "_ground", _ground)
        install(light, "parameter_schema", parameter_schema)
        install(light, "parameters", request)
        install(
            light,
            "TRANSFER",
            "普通抓放填 m=relation 和关系 r。特定层板、分格、区域、空位填 m=visual 和原句 desc，具体位置由视觉决定。",
        )
        install(vision, "ask", ask)
        install(vision, "plan_schema", plan_schema)
        install(truth, "visual_schema", visual_schema)
        install(truth, "project", project)
        for module in (light, protocol45):
            install(module, "normalize", normalize)
        for module in (runtime46, light_truth):
            install(module, "as_turn", as_turn)
        for module in (protocol45, light, vision, layout):
            install(module, "compile_preview", compile_preview)
        for module in (placement, layout):
            install(module, "VisualPlacementPlanner", PointPlanner)
        install(layout, "_schema", _schema)
        install(
            layout,
            "PROMPT",
            layout.PROMPT.replace(
                "多层或分格目标需同时给出对应层号layer、可见区域surface_bbox。",
                "依照原句与画面自主判断放置区域，推荐物体底部实际接触的支撑面上的点，避开背板和隔断。",
            ),
        )
        yield
