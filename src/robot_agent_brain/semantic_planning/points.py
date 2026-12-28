"""Point-only placement proposals. Identity and frame evidence stay with the caller."""

from jsonschema import ValidationError

from robot_agent_brain.v4.placement import VisualPlacementPlanner as LegacyPlanner
from robot_agent_brain.v4.vision import AXIS, NUMBER, array, ask, mark, obj, px, write

XY = array(AXIS, minItems=2, maxItems=2)
SINGLE = obj({"point_xy": {"anyOf": [XY, {"const": []}]}}, "point_xy")
GROUP = obj(
    {
        "placements": array(
            obj({"item_id": NUMBER, "point_xy": XY}, "item_id", "point_xy")
        )
    },
    "placements",
)
PROMPT = """你为机器人推荐二维放置中心。第一张图是原图，第二张是同帧编号图。
以用户原句为准，item 是待搬物，target 是静止目标。根据画面自行理解承载区域、层次、分区、内外及方位限制。
在符合要求的可见区域内推荐一个点，优先选空闲可承载处的中心，避开边框、隔板、背板和已有物体。未指定区域时自主选择。
坐标 [x,y] 按原图宽高分别归一化为 0 到 1000 的整数，左上为原点，向右、向下递增。"""


def evidence(observation):
    """Hide legacy surface subdivisions. They must not overrule the photo."""
    fields = ("id", "label", "kind", "color", "bbox_2d")
    return [{k: o[k] for k in fields if k in o} for o in observation["objects"]]


class PointPlanner(LegacyPlanner):
    def _check_frame(self):
        meta = self.frame.meta
        if any(self.observation.get(k, v) != v for k, v in meta.items()):
            raise ValueError("stale_placement_observation")
        if self.frame.image.size != self.images[1].size:
            raise ValueError("numbered_image_size_mismatch")
        if len(self.table) != len(self.observation["objects"]):
            raise ValueError("duplicate_observation_member")

    def verify(self, placements, members):
        self._check_frame()
        bound = {op["item"]: op["target"] for op, _ in members}
        if not placements:
            raise ValueError("point_unavailable")
        if (
            len(bound) != len(members)
            or len(placements) != len(bound)
            or {p["item_id"] for p in placements} != bound.keys()
        ):
            raise ValueError("placement_members_mismatch")
        used = {tuple(p["pixel_xy"]) for p in self.points}
        for p in placements:
            item = p["item_id"]
            target = bound[item]
            if (
                type(item) is not int
                or item == target
                or item not in self.table
                or target not in self.table
                or p.get("support_id", target) != target
            ):
                raise ValueError("placement_binding_mismatch")
            xy = p.get("point_xy")
            if (
                not isinstance(xy, list)
                or len(xy) != 2
                or any(type(v) is not int or not 0 <= v <= 1000 for v in xy)
            ):
                raise ValueError("invalid_placement_coordinates")
            pixel = px(xy, self.frame.image.size)
            if tuple(pixel) in used:
                raise ValueError("duplicate_placement_pixel")
            used.add(tuple(pixel))
            p["pixel_xy"] = pixel

    def plan(self, groups, instruction):
        self._check_frame()
        if not instruction.strip():
            raise ValueError("placement_instruction_missing")
        for n, (gid, members) in enumerate(groups.items(), 1):
            if not members or len({op["item"] for op, _ in members}) != len(members):
                raise ValueError("duplicate_or_empty_layout_members")
            single = len(members) == 1
            prompt = PROMPT + (
                "仅返回 point_xy。图像无法判断时返回空数组。"
                if single
                else "整体考虑布局。按搬运顺序返回 placements，每个 item_id 恰好一次。"
            )
            data = {
                "instruction": instruction,
                "objects": evidence(self.observation),
                "members": [
                    {"item": o["item"], "target": o["target"]} for o, _ in members
                ],
            }
            # Only a multi-step plan can require a separate group-specific instruction.
            intent = list(dict.fromkeys(op.get("description") for op, _ in members))
            if len(groups) > 1 or not single:
                data["intent"] = [d for d in intent if d and d != instruction]
            if self.points:
                data["reserved"] = [p["point_xy"] for p in self.points]
            for retry in range(2):
                try:
                    reply = ask(
                        self.model,
                        self.folder,
                        f"placement-{n}",
                        prompt,
                        data,
                        self.images,
                        SINGLE if single else GROUP,
                        retry,
                    )
                    if single:
                        if not reply["point_xy"]:
                            raise ValueError("point_unavailable")
                        placements = [
                            {
                                "item_id": members[0][0]["item"],
                                "point_xy": reply["point_xy"],
                            }
                        ]
                    else:
                        placements = reply["placements"]
                    self.verify(placements, members)
                    break
                except (ValueError, ValidationError) as exc:
                    if retry or str(exc) == "point_unavailable":
                        raise
                    data["correction"] = str(exc)[:200]
            self.attach(gid, members, placements)
        self.save()

    def save(self):
        write(self.folder / "placement_order.json", self.points)
        visible = [o for o in self.table.values() if o.get("bbox_2d")]
        mark(self.frame.image, visible, self.points).save(
            self.folder / "placements.png"
        )


def regional_targets(intent, instruction):
    """Preserve a structured, two-axis goal in the non-dispatchable preview.

    A first-class visual_target wins. A simple half-plane still compiles to
    the controller's native side. Never infer a region by rereading user text.
    """
    from ..contracts.task_intent import VisualTarget
    from ..planning.atomic_plan_validator import REGION_LATERAL_RELATIONS

    for index, op in enumerate(intent.operations, start=1):
        goal = op.placement_target
        if (
            op.visual_target
            or op.task_type not in {"pick_and_place", "release"}
            or not goal
            or not goal.region
            or goal.region in REGION_LATERAL_RELATIONS
        ):
            continue
        op.visual_target = VisualTarget(
            group_id=f"region-{index}",
            description=instruction,
        )
