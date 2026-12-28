"""Whole-group, observation-bound 2D candidates. Never an execution command."""

from jsonschema import ValidationError

from .vision import AXIS, BOX, NUMBER, array, ask, mark, obj, px, write

POINT = obj(
    dict(
        item_id=NUMBER,
        support_id=NUMBER,
        surface_bbox=BOX,
        layer=NUMBER,
        point_xy=array(AXIS, minItems=2, maxItems=2),
    ),
    "item_id",
    "point_xy",
)
PROMPT = """你是机器人放置点规划器。根据原图和编号图一次规划本组全部物体的放置中心，按建议搬运顺序返回。
坐标按原图左上角原点，右为+x，下为+y，均为0到1000整数。结合物体大小、支撑区域、其他占用和完整指令。
单个物体也应直接推荐可见空位。指定层号必须匹配，未指定时可任选可靠层板。多层、分格或region_required时为每点给出实际可见空闲承载区surface_bbox=[左,上,右,下]、support_id和已知层号layer，禁止使用整体包围框代替。只使用指定成员和指定支撑面，保持整体布局。无法确认可用区域时返回空数组。"""


class VisualPlacementPlanner:
    def __init__(self, model, folder, provider, observation, numbered):
        self.model, self.folder = model, folder
        self.frame, self.observation = provider, observation
        self.images = [provider.image, numbered]
        self.table = {o["id"]: o for o in observation["objects"]}
        self.points = []

    def verify(self, placements, members):
        by_item = {op["item"]: op["target"] for op, _ in members}
        if not placements:
            raise ValueError("support_region_unconfirmed")
        if (
            len(members) != len(by_item)
            or len(placements) != len(by_item)
            or {p["item_id"] for p in placements} != by_item.keys()
        ):
            raise ValueError("placement_members_mismatch")
        used = {tuple(p["pixel_xy"]) for p in self.points}
        pixels = []
        for p in placements:
            item = p["item_id"]
            support = by_item[item]
            x, y = p["point_xy"]
            a, b, c, d = self.table[support]["bbox_2d"]
            if not (a <= x <= c and b <= y <= d):
                raise ValueError(f"outside_support:{item}")
            dest = self.table[support]
            op = next(op for op, _ in members if op["item"] == item)
            if p.get("support_id", support) != support:
                raise ValueError("placement_support_mismatch")
            if "layer" in op and op["layer"] != p.get("layer"):
                raise ValueError("placement_layer_mismatch")
            regions = dest.get("surfaces", [])
            needed = bool(
                "layer" in op
                or dest.get("support")
                in {"multiple_surfaces", "compartments", "region_required"}
            )

            def within(box):
                l, t, r, f = box
                return (
                    a <= l <= x <= r <= c
                    and b <= t <= y <= f <= d
                    and l < r
                    and t < f
                    and box != [a, b, c, d]
                )

            if "surface_bbox" in p and not within(p["surface_bbox"]):
                raise ValueError("invalid_surface_region")
            if regions:
                if not any(
                    within(z["bbox_2d"])
                    and ("layer" not in p or z.get("layer") == p["layer"])
                    for z in regions
                ):
                    raise ValueError("outside_visible_region")
            elif needed and not p.get("surface_bbox"):
                raise ValueError("missing_surface_evidence")
            for obstacle in self.table.values():
                if obstacle["id"] in by_item or obstacle["id"] == support:
                    continue
                l, t, r, f = obstacle["bbox_2d"]
                if l <= a and t <= b and r >= c and f >= d:
                    continue
                if l < x < r and t < y < f:
                    raise ValueError(f"occupied:{item}:{obstacle['id']}")
            pixels.append(px([x, y], self.frame.image.size))
            key = tuple(pixels[-1])
            if key in used:
                raise ValueError("duplicate_placement_pixel")
            used.add(key)
        for p, pixel in zip(placements, pixels):
            p["pixel_xy"] = pixel

    def plan(self, groups, instruction):
        for n, (gid, members) in enumerate(groups.items(), 1):
            if len({op["item"] for op, _ in members}) != len(members):
                raise ValueError("duplicate_layout_member")
            data = {
                "instruction": instruction,
                "observation": self.observation,
                "group_id": gid,
                "members": [op for op, _ in members],
                "reserved": self.points,
            }
            schema = obj(
                dict(
                    group_id={"const": gid},
                    observation_id={"const": self.frame.meta["observation_id"]},
                    placements=array(POINT),
                ),
                "group_id",
                "observation_id",
                "placements",
            )
            response = None
            for retry in range(2):
                try:
                    response = ask(
                        self.model,
                        self.folder,
                        f"placement-{n}",
                        PROMPT,
                        data,
                        self.images,
                        schema,
                        retry,
                    )
                    placements = response["placements"]
                    self.verify(placements, members)
                    break
                except (ValidationError, ValueError) as exc:
                    if retry or str(exc) == "support_region_unconfirmed":
                        raise
                    data["correction"] = str(exc)[:300]
                    data["previous"] = response
            self.attach(gid, members, placements)
        self.save()

    def attach(self, gid, members, placements):
        refs = {op["item"]: place for op, place in members}
        for p in placements:
            p["support_id"] = next(
                op["target"] for op, _ in members if op["item"] == p["item_id"]
            )
            refs[p["item_id"]]["placement_2d"] = dict(
                self.frame.meta,
                point_xy=p["point_xy"],
                pixel_xy=p["pixel_xy"],
                coordinate_system="image_normalized_1000",
            )
            self.points.append(dict(p, group_id=gid))

    def save(self):
        write(self.folder / "placement_order.json", self.points)
        mark(self.frame.image, self.table.values(), self.points).save(
            self.folder / "placements.png"
        )
