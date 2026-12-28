"""Direct layout planning. The model chooses destinations, never a skill graph."""

import re

from jsonschema import Draft202012Validator, ValidationError

from ..semantic_context import VISUAL
from .placement import VisualPlacementPlanner
from .vision import AXIS, BOX, NUMBER, array, ask, compile_preview, obj, write


def layout_candidate(instruction, mode):
    # Truth mode reaches this entry via the robot-only layout gate in the web
    # service. Photo modes have no editor and need no explicit actor.
    if mode == "sim_truth":
        return True
    from ..semantics.action_language import evidence

    cues = evidence(instruction)
    return "L" in cues or bool(
        re.search(
            r"整齐|排布|排开|分区|(?:分|分别).{0,20}(?:区域|两边|两侧)|\b(?:neatly|in groups|in zones)\b",
            instruction,
            re.IGNORECASE,
        )
    )


PROMPT = """你负责把当前编号图里的已有物体排布到可见支撑面。第一张为原图，第二张为同帧编号图。
单个整体排布目标用 status=layout。按本轮指令选出全部应搬的 member_ids，support_id 是承载它们的表面编号。
count 是实际应搬物体总数，不是组数。结合颜色、位置、排除条件和明确数量；要求全部时包含每个匹配实例。
只用本帧编号。历史计划未执行，记忆仅补充目标。优先保持明确条件。
直接给出所有成员的推荐中心，placements 数组顺序就是建议的搬运顺序。每个编号恰好一个点。
按原图左上角为原点，向右为 x，向下为 y，两轴范围均为 0 至 1000 的整数。结合物体大小、可见边界与占用。
{target_instructions}布局有多种解时自行选择成员分组、朝向、间距和摆放范围，保留整体形状和指定分区。分组应有清晰间隔。
只有无法确定成员范围、数量不足或看不到可靠支撑区域时返回对应原因。普通目标关系、取消或还含独立动作的组合任务用 standard。"""


def _schema(ids, arms):
    identity = {"type": "integer", "enum": ids}
    fields = {"item_id": identity, "point_xy": array(AXIS, minItems=2, maxItems=2)}
    if arms == 2:
        fields["arm"] = {"enum": ["arm1", "arm2"]}
    required = list(fields)
    if VISUAL.get() is None:
        fields.update(surface_bbox=BOX, layer=NUMBER)
    binding = {
        "status": {"const": "layout"},
        "support_id": identity,
        "count": {"type": "integer", "minimum": 1},
        "member_ids": array(identity, minItems=1),
        "placements": array(obj(fields, *required), minItems=1),
    }
    return {
        "anyOf": [
            obj(binding, *binding),
            obj(
                {
                    "status": {
                        "enum": [
                            "members_unclear",
                            "insufficient_members",
                            "support_unconfirmed",
                            "standard",
                        ]
                    }
                },
                "status",
            ),
        ]
    }


def _binding(answer):
    ids = answer["member_ids"]
    if len(ids) != answer["count"] or len(set(ids)) != len(ids):
        raise ValueError("layout_member_count_invalid")
    if answer["support_id"] in ids:
        raise ValueError("support_cannot_be_moved")
    return answer["support_id"], frozenset(ids)


def _valid_selection(answer, schema):
    """Lock an otherwise correct selection even if point syntax was invalid."""
    if not isinstance(answer, dict) or answer.get("status") != "layout":
        return None
    fields = schema["anyOf"][0]["properties"]
    for key in ("count", "support_id", "member_ids"):
        if not Draft202012Validator(fields[key]).is_valid(answer.get(key)):
            return None
    try:
        return _binding(answer)
    except ValueError:
        return None


def _clarify(reason):
    message = {
        "members_unclear": "请指定要参与布局的物体。",
        "insufficient_members": "画面中可确认的物体数量不足，请确认要搬运的数量。",
        "support_unconfirmed": "无法确认可用的支撑区域，请提供能看清目标区域的画面。",
    }[reason]
    return {"status": "clarify", "skills": [], "question": message}


def direct_layout(planner: VisualPlacementPlanner, instruction, memory, arms, hands):
    """Resolve members and propose all points together, then deterministically compile.

    None explicitly delegates a non-layout or compound request to the normal
    planner. Invalid points can never trigger a normal or partial plan.
    """
    objects = planner.observation["objects"]
    if not objects:
        return _clarify("members_unclear")
    if len(planner.table) != len(objects):
        raise ValueError("duplicate_observation_id")
    data = {
        "instruction": instruction,
        "observation": planner.observation,
        "operation_memory": memory,
        "arms": arms,
        "confirmed_hands": hands,
    }
    schema = _schema(list(planner.table), arms)
    locked = None
    for retry in range(2):
        answer = None
        try:
            answer = ask(
                planner.model,
                planner.folder,
                "placement-1",
                PROMPT.replace("{target_instructions}", (
                    "多层或分格目标需同时给出对应层号layer、可见区域surface_bbox。"
                    if VISUAL.get() is None else
                    "依照原句与画面自主判断放置区域，推荐物体底部实际接触的支撑面上的点，避开背板和隔断。"
                )),
                data,
                planner.images,
                schema,
                retry,
            )
            if answer["status"] == "standard":
                if retry:
                    raise ValueError("layout_repair_changed_route")
                return None
            if answer["status"] != "layout":
                return _clarify(answer["status"])
            binding = _binding(answer)
            if locked is not None and locked != binding:
                raise ValueError("layout_repair_changed_binding")
            locked = binding
            target, ids = locked
            points = answer["placements"]
            # Coverage is checked against the declared selection, not against
            # whatever subset the point generator happened to return.
            planner.verify(
                points, [({"item": item, "target": target}, None) for item in ids]
            )
            break
        except (ValidationError, ValueError) as exc:
            if retry:
                raise
            if isinstance(exc, ValidationError):
                answer = exc.instance
                locked = _valid_selection(answer, schema)
            data["previous"] = answer
            data["correction"] = str(exc)[:300]
            if locked:
                data["fixed_selection"] = {
                    "support_id": locked[0],
                    "member_ids": sorted(locked[1]),
                }
    skills = [
        {
            "skill": "PickAndPlace",
            "item": p["item_id"],
            "target": target,
            "step": 1,
            "arm": p.get("arm", "arm1"),
            "relation": "visual_placement",
            "group_id": "layout-1",
            "description": instruction,
        }
        for p in points
    ]
    return {"status": "ready", "skills": skills}, points


def compile_layout(planner, choice, arms, hands):
    if isinstance(choice, dict):
        plan, points = choice, []
    else:
        plan, points = choice
    rows, groups, predicted = compile_preview(
        plan, planner.observation["objects"], arms, hands
    )
    if points:
        planner.attach("layout-1", groups["layout-1"], points)
        planner.save()
    write(planner.folder / "compiled_skills.json", plan)
    return plan, rows, groups, predicted
