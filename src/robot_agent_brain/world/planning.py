"""Task-only planner. Both routes bind against the same immutable world snapshot.

Pixel coordinates and frame-local IDs never identify a world entity. The model
can refer to an absent object by *intent*, without creating an instance.
"""

from __future__ import annotations

import re
from math import isfinite
from pathlib import Path

from jsonschema import Draft202012Validator

from ..contracts.measured_length import LENGTH, UNITS, number, quoted_length
from ..response_language import language, turn_language
from ..semantic_context import VISUAL
from ..semantic_planning.camera import CameraProbe
from ..semantic_planning.parser import _COLORS, _matches, _norm
from ..semantic_planning.visual_names import name_key, object_words
from ..v4.catalog import TaskSkillCatalog as Catalog
from ..v4.vision import NUMBER, TEXT, ask, mechanism_state, obj, plan_schema, write
from .handoff import SELECT, validate_handoff
from .revisions import (
    NeedsClarification,
    active_index,
    check_revision,
    offer_links,
    remember_revision,
)

ROLE = obj(
    {
        "name": TEXT,
        "selection": SELECT,
        "entity_id": {"anyOf": [NUMBER, {"type": "null"}]},
        "constraint": TEXT,
    },
    "name",
    "selection",
    "entity_id",
)

PROMPT = """你负责为机器人生成本轮完整任务技能。只输出 JSON。
objects 是共享图的物体摘要，entity_id 跨视野稳定。visible=false 意味着该实例需重新定位，仍可分配任务。
item 是搬运源或操作对象，target 是目的物或参照物。name 照录用户原句中的名词，constraint 保留该角色的颜色、方位、范围等明确限制。
若角色在图中无可信匹配，保留其原名并填 entity_id=null，交由控制端寻找。不得用其他物体替代或捏造 ID。
selection 用 unique 表示单一明确的类名，多个可能的源先澄清。未指定具体实例的普通放置目标用 any_matching，
有多个合格目标时留空 ID 由控制端任选。用户指定某个实例或使用指代时用 specific，无法确定是哪一个才 clarify。
区分两种位置。恢复过去实际所在位置才用 target.selection=previous_location。调整未完成的计划时，沿用原计划位置指继承对应操作的目标、关系和参数。已持有的源可用 held。指代或上位类别匹配到具体实例时，name 必须使用该实例在表中的 label，constraint 照录原始指代或类别限定。不要将指代词当成物体名。
上次规划不证明动作完成，只认当前共享图的手部和物体状态。手部字段缺失表示未知，可以给出待核验计划。
只执行当前指令，历史仅用于指代与修订。取消用 cancel，无法表达用 unsupported，主动澄清时给出具体问题。
导航、找物、抓取细节由控制端完成。跨区域搬运仍是一次 PickAndPlace，已有持物改用 PlaceOn。
已确认的位置与 previous_location 足以规划，当前不在视野、需要导航或夹爪当前为空都不是澄清理由。要求复原位置时，若源物唯一且 previous_location.target 已确认，空手直接输出 PickAndPlace，已持有才用 PlaceOn，target.selection=previous_location，按上一次关系还原。control_feedback 中已确认的部分效果优先于计划，不能重复已完成动作。
仅在放入机构内部且未打开时先 Open。视觉选点本身不要求开门。外部表面不加 Open，内部视觉放置如需打开须明确列出 Open。遵守禁止开门等约束，有冲突则澄清。所有技能按依赖顺序列全，step 从 1 连续编号，同一步可有多个技能。
双臂左 arm1 右 arm2。仅在关系足以表达完整放置要求时用 inside/on/left/right/front/behind。若要在某个面上再选择局部位置、空位、边角、分区、多层承载面或图案点位，不可简化成 on 或方向，必须用
visual_placement，description 保留完整要求，相同布局使用同一个 group_id。即便目标在当前视野外或图中缺失，如需在目标上选择承载层面、分格、区域、空位，同样填写 visual_placement 和完整描述，留待到达现场后确认。
只有用户明确指定距离或角度才输出数值和 quantity_text，后者必须逐字引用用户指定的数值和单位。不设默认距离或角度。
"""


# Reuse R1's bilingual measurement grammar. No task or role is inferred here.
_DEGREES = re.compile(
    LENGTH.pattern.split("(?P<unit>")[0] + r"(?:°|度|deg(?:rees?)?)(?![a-z])",
    re.IGNORECASE,
)


def _measurements(text):
    result = {"distance_m": {}, "angle_deg": {}}
    for key, pattern in (("distance_m", LENGTH), ("angle_deg", _DEGREES)):
        for m in pattern.finditer(text):
            try:
                if key == "distance_m":
                    n, unit = quoted_length(m[0])
                    value = n * UNITS[unit][0]
                else:
                    value = number(m["number"].lower())
            except (ValueError, KeyError, OverflowError):
                continue
            if isfinite(value) and value > 0:
                result[key][m[0]] = value
    return result


def _revision_input(instruction, memory):
    """A clarification answer can complete a change already supplied by the user."""
    index = active_index(memory)
    if index is None or index == len(memory) - 1:
        return instruction
    current = _measurements(instruction)
    quotes = []
    for pending in reversed(memory[index + 1 :]):
        for field, values in _measurements(pending.get("goal") or "").items():
            if not current[field] and values:
                quotes.extend(values)
                current[field] = values
    return " ".join([instruction, *quotes])


def _active_evidence(instruction, memory):
    """Only validated measures of the active plan can survive a short revision."""
    index = active_index(memory)
    if index is None:
        return instruction
    active = memory[index]
    instruction = _revision_input(instruction, memory)
    current = _measurements(instruction)
    prior = _measurements(active.get("goal") or "")
    quotes = []
    for field, values in prior.items():
        # A new value supersedes a single operation, not a whole batch.
        if current[field] and len(active.get("steps", ())) <= 1:
            continue
        if active.get("question") and not current[field]:
            quotes.extend(values)
        for step in active.get("steps", ()):
            if field not in step:
                continue
            quote = step.get("quantity_text")
            choices = _measurements(quote)[field] if quote else values
            quotes.extend(
                text
                for text, value in choices.items()
                if abs(value - step[field]) <= 1e-8
            )
    return " ".join([instruction, *dict.fromkeys(quotes)])


def _offer_revision(schema, data, memory, instruction):
    """Offer edits only on an untouched batch. Never replay a partially executed plan."""
    if not memory:
        return {}
    active = memory[-1]
    prior = active.get("steps", ())
    if len(prior) < 2 or any(
        active.get(k) for k in ("completed", "executed", "control_feedback", "question")
    ):
        return {}
    if not Draft202012Validator(schema).is_valid({"status": "ready", "skills": prior}):
        return {}
    current = _measurements(instruction)
    if sum(map(len, current.values())) != 1:
        return {}
    edits = {}
    for field, values in current.items():
        for index, step in enumerate(prior):
            if field not in step:
                continue
            for quote, value in values.items():
                edits[str(len(edits) + 1)] = {
                    "index": index,
                    "quantity_text": quote,
                    field: value,
                }
    if edits:
        data["revision_options"] = [
            {
                "edit_id": key,
                "operation": prior[edit["index"]],
                "replace": {k: v for k, v in edit.items() if k != "index"},
            }
            for key, edit in edits.items()
        ]
        schema["anyOf"].insert(
            0,
            obj(
                {
                    "status": {"const": "revise_quantity"},
                    "edit_id": {"enum": list(edits)},
                },
                "status",
                "edit_id",
            ),
        )
    return edits


def _schema(arms, instruction=""):
    # Reuse the task catalog's skill-specific fields and arm constraints.
    schema = plan_schema(arms)
    ready = next(
        s for s in schema["anyOf"] if s["properties"]["status"]["const"] == "ready"
    )
    variants = ready["properties"]["skills"]["items"]["anyOf"]
    for skill in list(variants):
        props = skill["properties"]
        for role in Catalog.by_name[props["skill"]["const"]].roles:
            props[role] = ROLE
        # Standalone calls lack the VISUAL context. Split the legacy
        # combined grammar exactly as the camera route does.
        if "base_relation" in props:
            props.pop("base_relation")
            props.pop("layer")
            # Decide the placement mode before generating the target's
            # discriminating attributes, as in the camera entry point.
            for field in ("target", "distance_m", "group_id", "description"):
                props[field] = props.pop(field)
            rels = props["relation"]["enum"]
            visual = dict(props, relation={"const": "visual_placement"})
            visual.pop("distance_m")
            variants.append(obj(visual, *skill["required"], "group_id", "description"))
            props["relation"] = {"enum": [r for r in rels if r != "visual_placement"]}
            props.pop("description")
            props.pop("group_id")
    # Isolate numeric parameters from the ordinary action grammar. A
    # measurement requires a source span just as a selected instance does.
    evidence = _measurements(instruction)
    for skill in list(variants):
        props = skill["properties"]
        measures = {
            key: props.pop(key) for key in ("distance_m", "angle_deg") if key in props
        }
        for field, rule in measures.items():
            if evidence[field]:
                variants.append(
                    obj(
                        dict(
                            props,
                            quantity_text={"enum": list(evidence[field])},
                            **{field: rule},
                        ),
                        *skill["required"],
                        "quantity_text",
                        field,
                    )
                )
    return schema


def _objects(snapshot, robot, images):
    """Project only state that can inform a task. Do not forward other robots' pixels."""
    visible = set(robot.get("visible_ids", ())) if images else set()
    observation_id = robot.get("observation_id")
    for entity in snapshot["entities"]:
        if entity["state"] == "removed":
            continue
        row = {
            k: entity[k]
            for k in ("entity_id", "kind", "label", "state", "aliases")
            if k in entity
        }
        attrs = entity.get("attributes") or {}
        for field in ("support", "open_state", "color"):
            value = entity.get(field) or attrs.get(field)
            if value:
                row[field] = value
        if state := mechanism_state(dict(row, kind=name_key(row["kind"]))):
            row["open_state"] = state
        if entity.get("color_conflict"):
            row["color_conflict"] = True
            row.pop("color", None)
        for field in ("location", "previous_location"):
            if entity.get(field):
                row[field] = {
                    k: v
                    for k, v in entity[field].items()
                    if k in ("region_id", "relation", "target", "robot_id", "arm")
                }
        last = entity.get("last_observation") or {}
        row["visible"] = bool(
            row["entity_id"] in visible
            and observation_id
            and last.get("observation_id") == observation_id
            and last.get("camera_id") == robot.get("camera_id")
            and last.get("bbox_2d")
            and row["state"] == "confirmed"
        )
        if row["visible"]:
            row["bbox_2d"] = last["bbox_2d"]
        yield row


def _context_rows(objects, instruction, memory, hands):
    """Limit off-camera facts to requested names, last roles and their supports."""
    keep = set(hands.values())
    # A clarification may have no compiled steps yet. Include earlier goals
    # for retrieval so an off-camera role survives a short user reply.
    text = _norm(" ".join([instruction, *(turn.get("goal", "") for turn in memory)]))
    for turn in memory:
        for step in turn.get("steps", ()):
            for field in ("item", "target"):
                previous = step.get(field)
                if isinstance(previous, dict):
                    keep.add(previous.get("entity_id"))
    for row in objects:
        if row["visible"] or any(
            word and _norm(word) in text
            for word in (*object_words(row), *row.get("aliases", ()))
        ):
            keep.add(row["entity_id"])
    keep.discard(None)
    # Provide a small inventory to resolve broader semantic categories when
    # there is no current view and no literal name matches.
    if not keep:
        return objects[-48:]
    for row in objects:
        if row["entity_id"] in keep:
            for key in ("location", "previous_location"):
                keep.add(row.get(key, {}).get("target"))
    return [r for r in objects if r["entity_id"] in keep]


def _quick(
    engine,
    folder,
    instruction,
    robot,
    objects,
    arms,
    *,
    history=False,
    allow_view=False,
):
    """Only fresh boxes enter spatial parsing. Historical matches bind separately."""
    probe = CameraProbe(engine, {"observation_id": robot.get("observation_id")})
    task = probe.probe(instruction)
    if not task or task == "standard":
        return None
    obs = dict(
        probe.meta,
        objects=[
            dict(o, id=o["entity_id"], _history_only=history)
            for o in objects
            if o["visible"] or (history and o["state"] == "confirmed")
        ],
    )
    result = probe.fill(instruction, task, obs, arms)
    write(folder / "semantic.json", probe.trace)
    # An unqualified destination may explicitly defer the choice of a peer
    # to control. An ambiguous source or constrained destination cannot.
    trace = probe.trace
    slots = trace.get("robot_slots", {})
    params = trace.get("parameters")
    if history and (
        (params or {}).get("r") == "near"
        or any(m.get("direction") for m in (slots.get("modifiers") or []))
        or any(m.get("selection") for m in slots.get("operands", {}).values())
        or trace.get("reason") == "missing_position"
    ):
        return {"status": "needs_view"} if allow_view else None
    if (
        task == "PickAndPlace"
        and params
        and trace.get("reason") == "ambiguous_instance"
        and slots.get("missing", {})
        in (
            {"d": "ambiguous_instance"},
            {"s": "not_observed", "d": "ambiguous_instance"},
        )
        and set(slots["operands"]["d"]) <= {"name", "canonical_name"}
        and not slots.get("verify_access")
    ):
        probe.unlocated = (task, instruction, dict(params, d=None), slots)
    if probe.unlocated:
        _, _, params, slots = probe.unlocated
        if params.get("r") == "near":
            return None  # A relation to a missing reference cannot supply a support.
        op = {"skill": task, "step": 1, "arm": params["arm"], "item": params["s"]}
        for k in ("layer", "distance_m", "angle_deg"):
            if k in params:
                op[k] = params[k]
        if task == "PickAndPlace":
            op["target"] = params["d"]
            if params.get("m") == "visual":
                op.update(
                    relation="visual_placement",
                    description=instruction,
                    group_id="position-1",
                )
            else:
                op["relation"] = params["r"]
    elif result:
        slots = probe.trace["robot_slots"]
        op = result["skills"][0]
        if probe.trace.get("parameters", {}).get("r") == "near":
            # The reference is not the surface under it.
            op["reference_id"] = probe.trace["parameters"]["d"]
    else:
        return None
    for k, role in (("s", "item"), ("d", "target")):
        if role not in op:
            continue
        semantics = dict(slots["operands"][k])
        if k == "d" and "reference_id" in op:
            support = next(o for o in objects if o["entity_id"] == op["target"])
            semantics = {"name": support["label"]}
        direction = semantics.pop("selection", None)
        if direction:
            semantics["direction"] = direction
        selection = "any_matching" if role == "target" and not direction else "unique"
        op[role] = dict(semantics, selection=selection, entity_id=op[role])
    return {"status": "ready", "skills": [op]}


def _color(value):
    key = _norm(value or "")
    return _COLORS.get(key, key)


def _matching(role, table):
    """Class and explicit attribute equality, never a fuzzy nearest object."""
    name = name_key(role["name"])
    hits = [
        oid
        for oid, row in table.items()
        if name in {name_key(w) for w in (*object_words(row), *row.get("aliases", []))}
        and (not role.get("color") or _color(role["color"]) == _color(row.get("color")))
    ]
    # As in the frame parser, an exact name takes precedence over a broad
    # alias of another class. Do not collapse two objects with the same name.
    exact = [
        oid
        for oid in hits
        if _norm(role["name"])
        in (_norm(table[oid]["kind"]), _norm(table[oid]["label"]))
    ]
    return exact or hits


def _resolve(role, table, held, *, source=None, parsed=False):
    selection, oid = role["selection"], role["entity_id"]
    if not role["name"].strip():
        raise NeedsClarification("missing_role")
    if selection == "previous_location":
        previous = table.get(source, {}).get("previous_location") or {}
        oid = previous.get("target")
        if oid not in table or table[oid]["state"] != "confirmed":
            raise NeedsClarification("previous_location_unconfirmed")
    elif selection == "held":
        if (
            not held
            or (oid is not None and oid != held)
            or held not in _matching(role, table)
        ):
            raise NeedsClarification("holding_unconfirmed")
        oid = held
    else:
        matches = _matching(role, table)
        if source is not None and source in matches:
            if oid == source:
                raise NeedsClarification("same_instance")
            matches.remove(source)
        if oid is not None and oid not in table:
            raise NeedsClarification("foreign_entity")
        if oid is not None and table[oid]["state"] != "confirmed":
            oid = None
        if not parsed and oid is not None and not matches:
            # No trustworthy alias. Defer localization rather than accepting an
            # unrelated id solely because it exists in the graph.
            oid = None
        if selection == "specific" and oid is None:
            raise NeedsClarification("specific_reference_unresolved")
        if role.get("direction") and oid is None:
            # Historical pixel positions must never resolve a current-view selector.
            matches = []
        if (
            not (parsed and oid is not None)
            and _norm(role.get("constraint") or "") in ("", _norm(role["name"]))
            and not role.get("direction")
        ):
            if selection == "any_matching" and len(matches) > 1:
                oid = None
            elif selection == "unique" and len(matches) > 1:
                raise NeedsClarification("ambiguous_source")
            elif (
                oid is None
                and len(matches) == 1
                and table[matches[0]]["state"] == "confirmed"
            ):
                oid = matches[0]
        if not parsed and matches and oid is not None and oid not in matches:
            raise NeedsClarification("role_mismatch")
    row = table.get(oid, {})
    location = row.get("location", {})
    if row.get("color_conflict") and (
        role.get("color")
        or _matches(_norm(role.get("constraint") or role["name"]), _COLORS)
    ):
        raise NeedsClarification("color_unverified")
    if location.get("relation") == "held_by" and oid != held:
        raise NeedsClarification("held_elsewhere")
    bound = {"entity_id": oid}
    if oid is None or (not row.get("visible") and oid != held):
        bound["needs_localization"] = True
    # A known id plus a fresh graph lookup suffices for unqualified roles.
    if oid is None or set(role) - {"entity_id", "name", "canonical_name", "selection"}:
        bound["target_semantics"] = {k: v for k, v in role.items() if k != "entity_id"}
    return bound


def _anchor(role, table, memory):
    """A quoted historical name can identify an id only in the same task context.

    This is a reference check, never evidence of a completed action. Unrelated
    nouns, removed instances and unresolved historical roles are not bindings.
    """
    eid = role["entity_id"]
    if (
        role["selection"] == "specific"
        and not role.get("constraint")
        and len(_matching(role, table)) > 1
        # A bare guessed id does not prove which prior instance was intended.
        and not any(
            isinstance(step.get(field), dict) and step[field].get("entity_id") == eid
            for turn in memory or ()
            for step in turn.get("steps", ())
            for field in ("item", "target")
        )
    ):
        raise NeedsClarification("specific_reference_unresolved")
    if (
        role["selection"] != "specific"
        or eid not in table
        or not memory
        or _matching(role, table)
    ):
        return role
    for turn in reversed(memory):
        for step in turn.get("steps", ()):
            for field in ("item", "target"):
                old = step.get(field)
                if not isinstance(old, dict) or old.get("entity_id") != eid:
                    continue
                noun = _norm(old.get("name") or "")
                if len(noun) >= 2 and noun in _norm(role["name"]):
                    return dict(
                        role,
                        name=table[eid]["label"],
                        constraint=role.get("constraint", role["name"]),
                    )
    return role


def _compile(
    steps,
    table,
    hands,
    arms,
    robot_id,
    instruction,
    *,
    parsed=False,
    context=None,
    measures=None,
):
    """Lower both planners to Task references. Never expand a control-side skill."""
    table = dict(table)  # Copy on write. Predictions never alter the snapshot.
    known = dict(hands)
    carrying_unknown = set()
    state = {i: value for i, o in table.items() if (value := mechanism_state(o))}
    changed, locations = {}, {}
    rows, tasks, memory = [], [], []
    review = not any(o["visible"] for o in table.values())
    resolved = []
    previous = 0
    prerequisites = set()
    queue = list(reversed(steps))
    while queue:
        op = queue.pop()
        skill = Catalog.by_name[op["skill"]]
        if not parsed:
            op = {
                **op,
                **{field: _anchor(op[field], table, context) for field in skill.roles},
            }
            if "distance_m" in op or "angle_deg" in op:
                quote = op.get("quantity_text", "").strip()
                field = "distance_m" if "distance_m" in op else "angle_deg"
                expected = (measures or _measurements(instruction))[field].get(quote)
                if expected is None or abs(expected - op[field]) > 1e-8:
                    raise NeedsClarification("quantity_unconfirmed")
            if any(
                isinstance(op[key], float) and not isfinite(op[key])
                for key in ("distance_m", "angle_deg")
                if key in op
            ):
                raise NeedsClarification("invalid_quantity")
        arm = op["arm"]
        other = "arm2" if arm == "arm1" else "arm1"
        if not previous <= op["step"] <= previous + 1 or skill.arms > arms:
            raise NeedsClarification("step_or_arm_invalid")
        previous = op["step"]
        if arm in carrying_unknown or skill.arms == 2 and other in carrying_unknown:
            raise NeedsClarification("held_identity_unresolved")
        held = known.get(arm)
        review |= arm not in known
        source = _resolve(op["item"], table, held, parsed=parsed)
        item = source["entity_id"]
        name = skill.name
        dest = None
        target = None
        if "target" in skill.roles:
            dest = _resolve(
                op["target"],
                table,
                known.get(other) if skill.effect == "cooperate" else None,
                source=item,
                parsed=parsed,
            )
            target = dest["entity_id"]
            if item is not None and item == target:
                raise NeedsClarification("same_instance")
        if item is not None and (
            known.get(other) == item
            or table[item].get("location", {}).get("relation") == "held_by"
            and table[item]["location"].get("robot_id") != robot_id
        ):
            raise NeedsClarification("held_elsewhere")
        if held is not None and (held != item or skill.effect in ("open", "close")):
            raise NeedsClarification("hand_occupied")
        review |= bool(
            source.get("needs_localization") or (dest or {}).get("needs_localization")
        )
        params = source.copy()
        if skill.effect in ("open", "close"):
            applied = "open" if skill.effect == "open" else "closed"
            if state.get(item) == applied and (
                table[item]["visible"]
                or table[item].get("mechanism_confirmed")
                or item in changed
            ):
                continue
            if "angle_deg" in op and "distance_m" in op:
                raise NeedsClarification("mechanism_unit_conflict")
            params.update(
                {k: op[k] for k in ("distance_m", "angle_deg", "layer") if k in op}
            )
            if item is not None:
                changed[item] = state[item] = applied
        elif skill.effect == "acquire":
            if held is not None:
                continue
            if item is not None:
                known[arm] = item
            else:
                known.pop(arm, None)
                carrying_unknown.add(arm)
        elif skill.effect in ("transfer", "release"):
            if skill.effect == "release" and (held is None or item != held):
                raise NeedsClarification("empty_hand")
            placement = op["relation"]
            if op["target"]["selection"] == "previous_location":
                location = table[item]["previous_location"]
                if location.get("relation") in {
                    "inside",
                    "on",
                    "left",
                    "right",
                    "front",
                    "behind",
                }:
                    placement = location["relation"]
            requires_access = placement == "inside"
            if table.get(target, {}).get("support") in (
                "multiple_surfaces",
                "compartments",
            ) and placement in ("inside", "on"):
                # Ordinary relations cannot encode a position within this
                # structure. Keep the whole request for the future camera.
                placement = "visual_placement"
                op = dict(
                    op,
                    relation=placement,
                    description=instruction,
                    group_id=f"support-{target}",
                )
            if requires_access and state.get(target, "open") != "open":
                if (
                    state[target] == "unknown"
                    and held is None
                    and target not in prerequisites
                ):
                    prerequisites.add(target)
                    # Run the prerequisite through the same arm, binding and
                    # dependency checks. Its predicted effect prevents repeats.
                    mechanism = dict(op["target"], entity_id=target)
                    if mechanism["selection"] == "previous_location":
                        mechanism = {
                            "name": table[target]["label"],
                            "entity_id": target,
                            "selection": "specific",
                        }
                    queue.extend(
                        [
                            op,
                            {
                                "step": op["step"],
                                "arm": arm,
                                "skill": "Open",
                                "item": mechanism,
                            },
                        ]
                    )
                    continue
                raise NeedsClarification("open_required")
            if placement == "visual_placement":
                if not op.get("description", "").strip() or "distance_m" in op:
                    raise NeedsClarification("placement_intent_missing")
                dest.update(
                    placement_mode="visual",
                    description=op["description"],
                    group_id=op.get("group_id", str(op["step"])),
                    needs_placement=True,
                )
                review = True
            else:
                if any(k in op for k in ("group_id", "description")):
                    raise NeedsClarification("placement_intent_conflict")
                dest.update(placement_mode="relation", relation=placement)
                if "distance_m" in op:
                    dest["distance_m"] = op["distance_m"]
            if "reference_id" in op:
                dest["reference_id"] = op["reference_id"]
            if held is not None:
                name, params = "PlaceOn", dict(dest, source=source)
            else:
                params = {"PickUp": source, "PlaceOn": dest}
            if item and target:
                locations[item] = [placement, target]
            if item:
                table[item] = dict(
                    table[item],
                    location={"relation": placement, "target": target},
                    visible=False,
                )
            known[arm] = None
        else:
            params = {"source": source, "target": dest}
            if skill.arms == 2:
                review |= other not in known
            if skill.effect == "handover":
                if held is None or item != held or known.get(other) is not None:
                    raise NeedsClarification("handover_state_invalid")
                known[other], known[arm] = item, None
            else:
                if skill.effect == "cooperate":
                    if known.get(other) not in (None, target):
                        raise NeedsClarification("receiving_hand_occupied")
                    if target:
                        known[other] = target
                    else:
                        known.pop(other, None)
                        carrying_unknown.add(other)
                if item:
                    known[arm] = item
                else:
                    known.pop(arm, None)
                    carrying_unknown.add(arm)
        for owner, eid in known.items():
            if eid and eid in table:
                locations.pop(eid, None)
                previous_loc = table[eid].get("location", {})
                table[eid] = dict(
                    table[eid],
                    location={
                        "relation": "held_by",
                        "robot_id": robot_id,
                        "arm": owner,
                    },
                )
                if previous_loc.get("target"):
                    table[eid]["previous_location"] = previous_loc
        rows.append(
            {
                "command_id": str(len(rows) + 1),
                "skill_name": name,
                "arm": arm,
                "parameters": params,
                "depends_on": [rows[-1]["command_id"]] if rows else [],
            }
        )
        task = dict(op, skill=name, item=item)
        if dest:
            task["target"] = target
            if "relation" in dest:
                task["relation"] = dest["relation"]
        link = task.pop("prior_operation", None)
        tasks.append(task)
        summary = dict(task)
        for role in skill.roles:
            summary[role] = dict(op[role], entity_id=task[role])
        memory.append(summary)
        resolved.append(dict(summary, prior_operation=link) if link else summary)
    if not parsed and context:
        check_revision(
            resolved, _measurements(_revision_input(instruction, context)), context
        )
    return {
        "status": "review_required" if review else "ready",
        "task_skills": tasks,
        "semantic_steps": memory,
        "requires_control_review": review,
        "predicted": {"hands": known, "open_state": changed, "locations": locations}
        if rows
        else {},
        "visual_placement": any(t.get("relation") == "visual_placement" for t in tasks),
    }, rows


def plan(
    *,
    model,
    folder: Path,
    instruction: str,
    snapshot: dict,
    robot_id: str,
    arms: int,
    memory: list,
    mode: str,
    images: list,
    request_id: str,
    graph_first=False,
    allow_view=False,
    layout=None,
):
    """Build a preview and optional Task handoff without writing any robot state."""
    if (
        mode not in ("sim_vision", "real")
        or snapshot.get("retired")
        or snapshot["mode"] != mode
        or arms not in (1, 2)
    ):
        raise ValueError("invalid_world_scope")
    robot = snapshot["robots"].get(robot_id, {})
    hands = robot.get("hands", {})
    objects = list(_objects(snapshot, robot, images))
    memory = [
        turn
        for turn in memory
        if turn.get("world_id", snapshot["world_id"]) == snapshot["world_id"]
    ]
    table = {row["entity_id"]: row for row in objects}
    if graph_first:
        for entity in snapshot["entities"]:
            if entity["entity_id"] in table and entity.get("mechanism_source") in (
                "mechanism_confirmed",
                "entity_corrected",
            ):
                table[entity["entity_id"]]["mechanism_confirmed"] = True
    if not {oid for oid in hands.values() if oid is not None}.issubset(table):
        raise ValueError("unresolved_holding")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    result = {
        "runtime_mode": mode,
        "executed": False,
        "dispatchable": False,
        "request_id": request_id,
        "world_id": snapshot["world_id"],
        "world_revision": snapshot["world_revision"],
        "robot_id": robot_id,
        "task_skills": [],
        "semantic_steps": [],
        "light_task": False,
        "visual_placement": False,
        "requires_control_review": False,
        "predicted": {},
    }
    engine = getattr(VISUAL.get(), "engine", None)
    independent = not memory or (graph_first and memory[-1].get("completed"))
    if layout:
        try:
            compiled, rows = _compile(
                layout[0]["skills"],
                table,
                hands,
                arms,
                robot_id,
                instruction,
                parsed=True,
            )
            result["direct_layout"] = True
        except NeedsClarification:
            layout = None  # Additional skills may be necessary before placement.
    if (
        not layout
        and engine
        and independent
        and hands == {f"arm{i + 1}": None for i in range(arms)}
    ):
        proposal = _quick(
            engine,
            folder,
            instruction,
            robot,
            objects,
            arms,
            history=graph_first and not images,
            allow_view=allow_view,
        )
        if proposal and proposal["status"] == "needs_view":
            return dict(result, status="needs_view")
        if proposal:
            try:
                compiled, rows = _compile(
                    proposal["skills"],
                    table,
                    hands,
                    arms,
                    robot_id,
                    instruction,
                    parsed=True,
                )
                result["light_task"] = True
            except NeedsClarification:
                pass
    if not layout and not result["light_task"]:
        locale = turn_language(instruction, language())
        data = {
            "instruction": instruction,
            "operation_memory": memory,
            "arms": arms,
            "robot_id": robot_id,
            "region_id": robot.get("region_id"),
            "confirmed_hands": hands,
            "objects": _context_rows(objects, instruction, memory, hands),
        }
        evidence_text = _active_evidence(instruction, memory)
        schema = _schema(arms, evidence_text)
        prompt = PROMPT
        measures = _measurements(evidence_text)
        if any(measures.values()):
            data["quantity_options"] = [
                {"quantity_text": quote, field: value}
                for field, options in measures.items()
                for quote, value in options.items()
            ]
            prompt += (
                "\nquantity_options 是换算后的可用参数。动作指定距离或开合角度时，"
                "必须把对应选项的两个字段直接写入该技能，与 skill 同级。"
                "constraint 仅用于识别对象，不能代替技能参数。物体本身尺寸不作为动作参数。"
            )
        linked = False
        if evidence_text != instruction:
            prompt += "\n修订时距离或角度及 quantity_text 跟随原操作。重排步骤、插入动作、更换参照物或手臂时保留未修改的参数。不得在操作之间挪用参数。新任务不继承旧参数。"
            index = active_index(memory)
            linked = offer_links(schema, data, index)
            if index < len(memory) - 1:
                # A question has no validated operations. Keep the original
                # request as the active revision, not another empty plan.
                data["pending_revision"] = [
                    {"instruction": turn.get("goal"), "question": turn["question"]}
                    for turn in memory[index + 1 :]
                ]
                data["operation_memory"] = data["operation_memory"][: index + 1]
                prompt += "\npending_revision 是尚未完成的修订指令。按这些指令指定的新顺序和目标编排，再用本轮答复补全或纠正条件。旧计划仅提供未修改的参数，不能恢复被修改的顺序。"
            if linked:
                prompt += "\n同一物体有重复操作。修订时用 prior_operation 引用上一批对应操作的 operation_id，每个最多一次。新增动作省略此字段。"
            if len(memory[index].get("steps", ())) > 1:
                prompt += (
                    "\n批次修订输出完整的剩余任务列表，不是差量。用户说其余步骤保持不变时，"
                    "这些步骤仍在待执行计划中，必须原样列出，不能只输出改过的步骤。"
                    "仅移除明确取消或已确认完成的步骤。独立新任务不要续接。"
                )
        if graph_first:
            prompt += (
                "\n当前观测可能有漏检或误分类。用户明确说出的普通名称，即使照片和共享图都找不到，也必须返回 ready "
                "并将该角色 entity_id 设为 null，name 保留用户原词，constraint 保留限定条件，交由控制端寻找。"
                "这同样适用于抓取源物体。禁止仅因看不到或名称不一致就反问位置、要求改名，或替换为外观相近的其他类别。"
                "明确指定历史实例却无法确定、多个源实例无法选择或指令本身信息不足时仍应澄清。"
            )
        if allow_view:
            schema["anyOf"].append(obj({"status": {"const": "needs_view"}}, "status"))
            prompt += "\n仅当用户要求按当前画面筛选物体或必须核验指定实例且现有信息不足时返回 status=needs_view。普通缺失目标保留语义，不因放置区域不可见而要求照片。"
        edits = _offer_revision(schema, data, memory, instruction)
        prompt += "\n问题语言 " + locale + "\n" + Catalog.describe(arms)
        prompt += "\n放置要求涉及支撑物的局部区域或空位时，必须使用 visual_placement，description 保留完整要求。对象 constraint 不可替代位置描述。"
        if edits:
            prompt += "\n优先判断是否只修改一项已有动作的距离或角度。若是，必须返回 status=revise_quantity 和 revision_options 中对应的 edit_id，系统会保留未修改的操作。其他情况按完整语义规划。"
        proposal = ask(
            model,
            folder,
            "task_skills",
            prompt,
            data,
            images,
            schema,
            reminder=(
                "先判断放置目标是整个物体还是物体上的局部位置。局部位置必须使用 relation=visual_placement，"
                "给出 group_id、description（保留原句与禁止条件）。只涉及整体目标才选 on 或 inside。"
            ),
        )
        if proposal["status"] == "revise_quantity":
            edit = edits[proposal["edit_id"]].copy()
            index = edit.pop("index")
            revised = list(memory[-1]["steps"])
            if linked:
                revised = [
                    dict(op, prior_operation=str(i + 1)) for i, op in enumerate(revised)
                ]
            revised[index] = {**revised[index], **edit}
            proposal = {"status": "ready", "skills": revised}
            Draft202012Validator(schema).validate(proposal)
        if proposal["status"] != "ready":
            if proposal["status"] == "clarify":
                remember_revision(result, memory, proposal)
            return dict(
                result, status=proposal["status"], question=proposal.get("question")
            )
        try:
            compiled, rows = _compile(
                proposal["skills"],
                table,
                hands,
                arms,
                robot_id,
                instruction,
                context=memory,
                measures=measures,
            )
        except NeedsClarification as exc:
            question = (
                "Which object or destination should I use? Please confirm the current state."
                if locale == "en-US"
                else "请确认当前操作对象、放置目标或机械臂的持物状态。"
            )
            questions = {
                "quantity_unconfirmed": (
                    "请确认要修改哪一步的距离或角度，以及其他步骤是否保持不变。",
                    "Which distance or angle should change, and should the other steps stay the same?",
                ),
                "previous_location_unconfirmed": (
                    "原来的位置还无法确认，你想放到哪里？",
                    "I can't confirm the original location. Where should I place it?",
                ),
                "specific_reference_unresolved": (
                    "你指的是哪一个？请补充它的位置或特征。",
                    "Which one do you mean? Please describe its location or appearance.",
                ),
                "ambiguous_source": (
                    "有多个符合条件的物体，你要操作哪一个？",
                    "Several objects match. Which one should I use?",
                ),
                "hand_occupied": (
                    "这只手还拿着物体，你想先把它放到哪里？",
                    "This arm is holding an object. Where should I place it first?",
                ),
            }
            if allow_view and str(exc) in (
                "specific_reference_unresolved",
                "color_unverified",
            ):
                return dict(result, status="needs_view")
            if str(exc) in questions:
                question = questions[str(exc)][int(locale == "en-US")]
            remember_revision(result, memory, proposal)
            return dict(result, status="clarify", question=question, reason=str(exc))
    result.update(compiled)
    if rows:
        result["handoff"] = {
            "schema_version": "world_task/1",
            "request_id": request_id,
            "world_id": snapshot["world_id"],
            "world_revision": snapshot["world_revision"],
            "robot_id": robot_id,
            "commands": rows,
            "executed": False,
            "dispatchable": False,
            "status": result["status"],
        }
        validate_handoff(result["handoff"])
    return result
