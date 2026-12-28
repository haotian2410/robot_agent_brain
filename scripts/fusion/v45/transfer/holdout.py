"""Independent held-out semantic probes, not photographed scenes. Never used by fitting."""

import random

from shared45 import freeze

from transfer.paths import OUT

SETS = [
    ("贴纸", "sticker", "文具盒", "pencil case"),
    ("徽章", "badge", "拉链袋", "zipper bag"),
    ("糖果", "candy", "铁盒", "tin"),
    ("纽扣", "button", "首饰盒", "jewelry box"),
    ("螺母", "nut", "零件盒", "parts box"),
    ("短绳", "cord", "收纳袋", "storage bag"),
    ("毛线球", "yarn ball", "针线盒", "sewing box"),
    ("耳塞", "earplug", "眼镜盒", "glasses case"),
]


def new():
    rng = random.Random(90463)
    data = []
    for n, (x, a, y, b) in enumerate(SETS):
        items = []
        left, right, goal, pad = rng.sample(range(2, 250), 4)
        en = n % 2 == 1

        def append(i, label, kind, color, box, items=items):
            items.append(
                {
                    "id": i,
                    "kind": kind.replace(" ", "_"),
                    "label": label,
                    "color": color,
                    "bbox_2d": box,
                }
            )

        append(left, "左边的白色" + x, a, "white", [129, 541, 223, 651])
        append(right, "右侧黑色" + x, a, "black", [783, 547, 875, 658])
        append(goal, "蓝色" + y, b, "blue", [426, 525, 608, 692])
        append(pad, "黄色软垫", "mat", "yellow", [280, 320, 367, 411])
        rng.shuffle(items)
        positive = [
            (
                f"麻烦你把白色{x}放进蓝色{y}里。",
                f"Please put the white {a} into the blue {b}.",
                left,
                goal,
                "inside",
                None,
            ),
            (
                f"请用左臂把右边的{x}放到软垫上。",
                f"With your left arm, place the {a} on the right on the mat.",
                right,
                pad,
                "on",
                "arm1",
            ),
            (
                f"把黑{x}放到白{x}左边",
                f"Put the black {a} to the left of the white {a}.",
                right,
                left,
                "left",
                None,
            ),
            (
                f"让右臂把左侧的{x}放在{y}后方",
                f"Use the right arm to put the left {a} behind the {b}.",
                left,
                goal,
                "behind",
                "arm2",
            ),
            (
                f"把右边那个{x}放到另一个的右边",
                f"Place the rightmost {a} to the right of the other one.",
                right,
                left,
                "right",
                None,
            ),
            (
                f"麻烦把白{x}放到{y}左手边",
                f"Put the white {a} on the left-hand side of the {b}.",
                left,
                goal,
                "left",
                None,
            ),
            (
                f"蓝色{y}前面放上黑色{x}",
                f"In front of the {b}, put the black {a}.",
                right,
                goal,
                "front",
                None,
            ),
            (
                f"将白色{x}放在黑色的后面",
                f"Please put the white {a} behind the black one.",
                left,
                right,
                "behind",
                None,
            ),
            (
                f"黑色的{x}，帮我放到黄色软垫的右边",
                f"Set the black {a} to the right of the yellow mat.",
                right,
                pad,
                "right",
                None,
            ),
            (
                f"用右手把黑色{x}放进{y}",
                f"Put the black {a} in the {b} using the right hand.",
                right,
                goal,
                "inside",
                "arm2",
            ),
        ]
        negative = [
            (f"把{x}放进{y}里", f"Put the {a} in the {b}.", "ambiguous"),
            (f"把两个{x}放到软垫上", f"Put two {a}s on the mat.", "multiple"),
            (
                f"不要将右边的{x}放入{y}",
                f"Don’t put the right {a} into the {b}.",
                "negated",
            ),
            (
                f"白{x}是不是放在{y}前面？",
                f"Is the white {a} in front of the {b}?",
                "query",
            ),
            (f"新增黑色{x}放在{y}后面", f"Add a black {a} behind the {b}.", "edit"),
            (
                f"把白色{x}放进{y}后把它拿出来",
                f"Put the white {a} into the {b} and take it back out.",
                "compound",
            ),
            (f"抓起左边的{x}和{y}", f"Pick up the left {a} and the {b}.", "multiple"),
            (f"把它放在{y}上", f"Place it on the {b}.", "context"),
            (f"把绿色的{x}放在{y}上", f"Put the green {a} on the {b}.", "absent"),
            (
                f"我没说要把黑色{x}放到{y}左侧",
                f"I never said to put the black {a} to the left of the {b}.",
                "negated",
            ),
        ]

        def add(text, tag, expected=None, items=items, en=en):
            data.append(
                {
                    "id": f"X{len(data) + 1:03d}",
                    "lang": "en" if en else "zh",
                    "text": text,
                    "kind": tag,
                    "expected": expected,
                    "objects": items,
                    "arms": 2,
                }
            )

        for zh, english, s, d, r, arm in positive:
            exp = {"s": s, "d": d, "r": r, "m": "relation"}
            if arm:
                exp.update(arm=arm)
            add(english if en else zh, "single", exp)
        for zh, english, tag in negative:
            add(english if en else zh, tag)
    return data


if __name__ == "__main__":
    data = new()
    assert len({x["text"] for x in data}) == len(data)
    freeze(OUT / "audit/holdout.json", data)
