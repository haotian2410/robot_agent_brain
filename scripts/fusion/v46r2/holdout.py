"""Labels and scene fixtures for the second validation. Not imported by the planner."""

from __future__ import annotations
from collections import Counter
import re
from paths46 import B, C, ROOT, digest, lines, read, dump_jsonl, freeze
from fixtures46 import Fixtures
from robot_agent_brain.scene.colors import ColorResolver

# Explicit OLS identities; names are sampled independently of a readout.
PAINT = [
    (38, "梨", "pear"),
    (42, "柠檬", "lemon"),
    (55, "茄子", "eggplant"),
    (56, "西红柿", "tomato"),
    (41, "白桃", "white peach"),
    (60, "玩具小汽车", "toy car"),
    (48, "洋葱", "onion"),
    (58, "西兰花", "broccoli"),
    (57, "苦瓜", "bitter melon"),
    (22, "木雕大象", "carved wooden elephant"),
]
HOLD = [
    (178, "牛油果", "avocado"),
    (179, "芒果", "mango"),
    (181, "山竹", "mangosteen"),
    (183, "烧杯", "beaker"),
    (184, "锥形瓶", "flask"),
]
OTHER = [
    (49, "胶带", "tape"),
    (50, "鼠标", "computer mouse"),
    (26, "易拉罐", "can"),
    (3, "棒球", "baseball"),
    (16, "手摇铃", "handbell"),
    (10, "记号笔", "marker"),
    (15, "魔方", "rubiks cube"),
    (19, "糖盒", "sugar box"),
    (37, "木勺", "wooden spoon"),
    (14, "马克杯", "mug"),
]
EMPTY = [
    (12, "篮子", "basket"),
    (14, "马克杯", "mug"),
    (17, "托盘", "tray"),
    (21, "试管", "test tube"),
    (33, "木箱", "wooden box"),
    (30, "塑料瓶", "plastic bottle"),
    (53, "小款收纳盒", "small storage box"),
    (61, "锅", "cooking pot"),
]
HUES = [
    ("橙色", "orange"),
    ("绿色", "green"),
    ("紫色", "purple"),
    ("黄色", "yellow"),
    ("蓝色", "blue"),
    ("红色", "red"),
]
AREAS = [
    ("正中间", "center", "center"),
    ("左侧", "left", "left_half"),
    ("右侧", "right", "right_half"),
    ("右后角", "back right corner", "right_back"),
    ("左前方", "front left", "left_front"),
    ("后半边", "back", "back_half"),
    ("左后角", "back left corner", "left_back"),
    ("前面", "front", "front_half"),
    ("右上角", "upper right corner", "right_front"),
    ("中间", "middle", "center"),
]
RELS = [
    ("左侧", "to the left of", "left_of"),
    ("右边", "to the right of", "right_of"),
    ("前方", "in front of", "front_of"),
    ("后面", "behind", "behind"),
    ("旁边", "next to", "near"),
]


def create(i, c=None, z=None, ref="table", rel="on", state=None):
    return dict(
        domain="scene_edit",
        operation="add",
        asset=i,
        color=ColorResolver.resolve(c) if c else None,
        region=z,
        reference=ref,
        relation=rel,
        initial_state=state,
    )


def build(fx):
    samples = []

    def put(kind, scene, text, want):
        samples.append(
            dict(
                id=f"R{len(samples) + 1:03d}",
                group=kind,
                scene=scene,
                lang="en" if text.isascii() else "zh",
                text=text,
                want=want,
            )
        )

    for i in range(50):
        j = i // 10
        k, a, x = (PAINT + HOLD)[(i * 7 + j) % 15]
        if j == 0:
            k, a, x = OTHER[i % 10]
        p, v, z = AREAS[(i + 3 * j) % 10]
        c, u = HUES[(i + 2 * j) % 6]
        en = (i + j * 2) % 5 == 4
        scene = "table" if i % 2 else "empty"
        text = [
            (
                f"在桌子{p}先加一个{a}吧",
                f"First, create a {x} at the {v} of the table.",
            ),
            (f"请往桌面{p}再添一件{c}{a}", f"Add a {u} {x} on the {v} of the desk."),
            (
                f"麻烦在工作台的{p}加上一个{a}",
                f"Please insert a {x} at the {v} of the work surface.",
            ),
            (
                f"桌子{p}新增一个{c}的{a}。",
                f"On the {v} of the table, create one {u} {x}.",
            ),
            (
                f"先在台面{p}给我增加一个{a}",
                f"Please create a {x} on the {v} of my table.",
            ),
        ][j][en]
        put("absolute", scene, text, create(k, u if j in (1, 3) else None, z))
    for i in range(50):
        j = i // 10
        en = (i + 2 * j) % 5 == 3
        k, a, x = (PAINT + HOLD)[(i + j * 2) % 15]
        n, b, y = (PAINT if j in (1, 3) else OTHER)[(i + 4 + j * 3) % 10]
        if n == k:
            n, b, y = PAINT[(i + j + 7) % 10]
        assert k != n
        c, u = HUES[(i + 1) % 6]
        d, v = HUES[(i + 3) % 6]
        p, h, rel = RELS[(i + 3 * j) % 5]
        multiple = j in (1, 3)
        # For same-kind anchors only one has the user-selected color.
        primary = (n, "center", v if multiple else None)
        extra = (
            n,
            "left_back" if rel in ("right_of", "front_of") else "right_front",
            u,
        )
        pairs = [primary, extra] if multiple else [primary]
        if len(pairs) > 1 and i % 2:
            pairs.reverse()
        scene = fx.make(*pairs)
        ref = pairs.index(primary) + 8
        text = [
            (f"先在{b}的{p}创建一个{a}。", f"First add a {x} {h} the {y}."),
            (
                f"在{d}{b}的{p}再增加一个{c}{a}",
                f"Add a {u} {x} {h} the {v} {y}, please.",
            ),
            (f"把一个{c}的{a}加到{b}{p}", f"Create a {u} {x} {h} the {y} for me."),
            (
                f"帮我在{d}的{b}{p}添上一个{a}",
                f"Please insert one {x} {h} the {v} {y}.",
            ),
            (
                f"给{b}{p}新建一个{c}的{a}吧",
                f"On the table, add a {u} {x} {h} the {y}.",
            ),
        ][j][en]
        put(
            "relative",
            scene,
            text,
            create(k, u if j in (1, 2, 4) else None, ref=ref, rel=rel),
        )
    for i in range(20):
        j = i // 5
        en = i % 5 == 4
        k, a, x = EMPTY[i % len(EMPTY)]
        p, w, z = AREAS[(3 * i) % 10]
        text = [
            (f"请添加一个空的{a}。", f"Add one empty {x}."),
            (
                f"桌面{p}请加个空{a}",
                f"Please create an empty {x} at the {w} of the desk.",
            ),
            (f"先增加一个空{a}", f"First, add an empty {x}."),
            (
                f"在桌面{p}再新建一个空的{a}吧",
                f"On the {w} of the table, add one empty {x}.",
            ),
        ][j][en]
        put(
            "initial_state",
            "empty" if i % 2 else "table",
            text,
            create(k, z=z if j in (1, 3) else None, state="empty"),
        )
    for i in range(30):
        j = i // 10
        en = (i + j) % 5 == 1
        k, a, x = (HOLD + PAINT)[i % 15]
        c, u = HUES[(i + 1) % 6]
        d, v = HUES[(i + 5) % 6]
        left = bool((i + j) % 2)
        pos, hh = ("左", "left") if left else ("右", "right")
        place = "left_half" if left else "right_half"
        anchor = (k, place, v)
        pair = (
            [anchor, (k, "right_half" if left else "left_half", HUES[(i + 2) % 6][1])]
            if j
            else [anchor]
        )
        if i % 3 == 0:
            pair.reverse()
        text = [
            (f"把{a}改成{c}吧", f"Recolor the {x} {u}, please."),
            (f"把最{pos}侧的{a}改成{c}。", f"Change the {hh}most {x} to {u}."),
            (f"请把{d}的{a}改为{c}", f"Paint the {v} {x} {u}, please."),
        ][j][en]
        put(
            "color",
            fx.make(*pair),
            text,
            dict(
                domain="scene_edit",
                operation="update_properties",
                asset=k,
                object_id=8 + pair.index(anchor),
                color=ColorResolver.resolve(u),
            ),
        )
    for i in range(10):
        k, a, x = OTHER[i]
        text = (
            f"把桌上的{a}删掉。"
            if i % 5 != 2
            else f"Remove the {x} from my table, please."
        )
        put(
            "remove",
            fx.make((k, "center", None)),
            text,
            dict(domain="scene_edit", operation="remove", asset=k, object_id=8),
        )
    for i in range(50):
        k, a, x = PAINT[(i + 3) % 10]
        n, b, y = OTHER[(i * 3 + 3) % 10]
        en = (i + i // 10) % 5 == 1
        scene = None
        p, h, r = RELS[(i + i // 10) % 4]
        if i < 20:
            p, h, z = [AREAS[m] for m in (1, 2, 3, 4, 6, 7, 8)][i % 7]
            t = [
                (f"把{a}挪到桌子{p}去。", f"Shift the {x} to the {h} of the table."),
                (
                    f"请把桌上的{a}移到台面{p}",
                    f"Move the {x} to the {h} of the desktop.",
                ),
            ][i // 10][en]
            put(
                "move_absolute",
                fx.make((k, "center", None)),
                t,
                dict(
                    domain="scene_edit",
                    fast=False,
                    operation="move",
                    object_id=8,
                    region=z,
                ),
            )
        elif i < 40:
            # Begin on a different side to require a real change.
            region = {
                "left_of": "right_half",
                "right_of": "left_half",
                "front_of": "back_half",
                "behind": "front_half",
            }[r]
            scene = fx.make((n, "center", None), (k, region, None))
            t = [
                (f"将{a}挪到{b}的{p}。", f"Move the {x} {h} the {y}."),
                (f"把{a}移动到{b}{p}吧", f"Shift the {x} {h} the {y}, please."),
            ][i // 10 - 2][en]
            put(
                "move_relative",
                scene,
                t,
                dict(
                    domain="scene_edit",
                    fast=False,
                    operation="move",
                    object_id=9,
                    reference=8,
                    relation=r,
                ),
            )
        else:
            scene = fx.make(
                (n, "center", None),
                (
                    k,
                    {
                        "left_of": "right_half",
                        "right_of": "left_half",
                        "front_of": "back_half",
                        "behind": "front_half",
                    }[r],
                    None,
                ),
            )
            t = (
                f"让机械臂把{a}移到{b}{p}。"
                if not en
                else f"Use the robot arm to move the {x} {h} the {y}."
            )
            put(
                "move_robot",
                scene,
                t,
                dict(
                    domain="robot_task",
                    operation="PickAndPlace",
                    object_id=9,
                    reference=8,
                    relation=r,
                ),
            )
    for i in range(20):
        k, a, x = PAINT[i % 10]
        n, b, y = OTHER[i % 10]
        en = i % 5 == 4
        if i < 10:
            dx = (i % 5 + 1) * 4
            dy = 3 * (i // 5 + 1)
            text = (
                f"在桌面世界坐标 X={dx}厘米、Y={dy}厘米处添加一个{a}"
                if not en
                else f"Create a {x} at world X={dx} cm, Y={dy} cm on the table."
            )
            put(
                "absolute_metric",
                "table",
                text,
                dict(
                    domain="scene_edit",
                    fast=False,
                    operation="add",
                    asset=k,
                    x_cm=dx,
                    y_cm=dy,
                ),
            )
        else:
            p, h, r = RELS[i % 4]
            cm = 20 + i % 5
            text = (
                f"在{b}{p}加一个{a}，中心距是{cm}厘米。"
                if not en
                else f"Add one {x} {h} the {y}, {cm} cm center to center."
            )
            put(
                "relative_metric",
                fx.make((n, "center", None)),
                text,
                dict(
                    domain="scene_edit",
                    fast=False,
                    operation="add",
                    asset=k,
                    reference=8,
                    relation=r,
                    center_cm=cm,
                ),
            )
    for i in range(30):
        k, a, x = PAINT[i % 10]
        n, b, y = OTHER[(2 * i + 3) % 10]
        en = i % 5 == 4
        scene = fx.make((k, "left_half", None), (n, "right_half", None))
        t = [
            (f"先不要再加{a}了。", f"Please do not add a {x} yet."),
            (f"先添加一个{a}，再把{b}移到后边", f"Add a {x}, then move the {y} back."),
            (f"桌上的{a}有没有被删除？", f"Did anyone remove the {x}?"),
            (f"再加两个{a}在{b}旁边", f"Add two more {x}s beside the {y}."),
            (
                f"把{b}身边另一个{a}也改成白色吧",
                f"Paint the other {x} near the {y} white too.",
            ),
            (f"在空的{b}左边增加一个{a}", f"Add a {x} to the left of the empty {y}."),
        ][i // 5][en]
        put("guards", scene, t, dict(fast=False, operation="unsupported"))
    return samples


def main():
    fx = Fixtures()
    try:
        rows = build(fx)
    finally:
        fx.close()
    norm = lambda s: re.sub(r"[，。！？?!.\s,]", "", s.casefold())
    key = lambda rows: set(norm(r["text"]) for r in rows)
    new = key(rows)
    labels = read(ROOT / "round2/training/labels.json")
    trained = {
        norm(s)
        for s in [
            *labels,
            *read(C / "training.json")["domain"],
            *read(C / "domain_extra.json"),
            *read(B / "heads/training.json")["task"],
        ]
    }
    old = set().union(
        *(
            key(lines(ROOT / "inputs" / (name + ".jsonl")))
            for name in ("edits", "boundaries", "history", "negative", "memory")
        ),
        key(lines(B / "robot.jsonl")),
        key(lines(ROOT / "development.jsonl")),
    )
    old.update(key(read(ROOT / "round2/dev/current.json")))
    meta = dict(
        n=len(rows),
        distinct=len(new),
        lang=Counter(x["lang"] for x in rows),
        kinds=Counter(x["group"] for x in rows),
        train=sorted(new & trained),
        other=sorted(new & old),
    )
    print(meta)
    assert len(rows) == len(new) == 260 and not new & (trained | old)
    dump_jsonl(ROOT / "round2/holdout.jsonl", rows)
    freeze(ROOT / "round2/holdout.json", meta)


if __name__ == "__main__":
    main()
