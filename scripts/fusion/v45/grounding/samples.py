"""Evaluation fixtures only. Hand-labelled before running either planner. Boxes in pixels."""

import os
from pathlib import Path

from PIL import Image
from shared45 import R, digest, freeze, read

from grounding.workspace import PREVIOUS, ROOT

# Every object required for identifying the endpoints and same-kind distractors.
# Labels in this file are never supplied to either camera path.
REAL = [
    (
        "B001_000",
        [
            ("饮料罐", 16, 86, 60, 156),
            ("瓶子", 169, 106, 196, 177),
            ("毛巾", 99, 177, 193, 256),
        ],
        [
            ("把饮料罐放在毛巾上", 0, "on", 2),
            ("白色瓶子放到绿色罐子右边", 1, "right", 0),
        ],
    ),
    (
        "B001_003",
        [
            ("瓶子", 0, 97, 51, 192),
            ("杯子", 135, 109, 168, 169),
            ("毛巾", 4, 68, 107, 135),
        ],
        [
            ("把蓝色瓶子放到黄毛巾前方", 0, "front", 2),
            ("Put the cup to the left of the bottle.", 1, "left", 0),
        ],
    ),
    (
        "B011_001",
        [
            ("胡萝卜", 204, 90, 245, 135),
            ("锅", 30, 51, 90, 116),
            ("瓶子", 18, 57, 43, 132),
        ],
        [
            ("胡萝卜请放进锅里", 0, "inside", 1),
            ("把瓶子放到胡萝卜左边吧", 2, "left", 0),
        ],
    ),
    (
        "B021_001",
        [
            ("番茄", 221, 82, 256, 128),
            ("布", 96, 144, 191, 256),
            ("盘子", 207, 98, 256, 146),
        ],
        [("帮我把番茄摆在白布上", 0, "on", 1), ("把白布放到盘子后面", 1, "behind", 2)],
    ),
    (
        "B023_002",
        [("香蕉", 105, 100, 148, 160), ("罐头", 165, 103, 215, 179)],
        [
            ("把香蕉搁到罐头的右侧", 0, "right", 1),
            ("Place the can in front of the banana.", 1, "front", 0),
        ],
    ),
    (
        "B112_002",
        [
            ("叉子", 48, 84, 109, 132),
            ("勺子", 119, 137, 198, 178),
            ("勺子", 188, 88, 224, 146),
        ],
        [
            ("把红色勺子放到叉子右方", 1, "right", 0),
            ("叉子放到右边那把勺子的前面", 0, "front", 2),
        ],
    ),
    (
        "B021_006",
        [
            ("辣椒", 18, 153, 60, 197),
            ("毛巾", 123, 102, 197, 245),
            ("寿司", 217, 203, 245, 250),
        ],
        [("把红辣椒放到黄毛巾上", 0, "on", 1), ("把寿司放在辣椒后方", 2, "behind", 0)],
    ),
    (
        "B023_011",
        [
            ("鸡腿", 26, 74, 71, 129),
            ("锅", 78, 53, 146, 117),
            ("布", 164, 88, 225, 151),
            ("刷子", 128, 143, 179, 213),
        ],
        [
            ("把鸡腿放进那个锅里", 0, "inside", 1),
            ("Set the brush on the green cloth.", 3, "on", 2),
        ],
    ),
    (
        "B061_007",
        [
            ("茄子", 187, 165, 225, 230),
            ("勺子", 46, 95, 90, 143),
            ("锅", 85, 40, 160, 110),
        ],
        [("勺子放进锅里就好", 1, "inside", 2), ("把茄子放在勺子的右边", 0, "right", 1)],
    ),
    (
        "B101_004",
        [
            ("杯子", 81, 0, 129, 50),
            ("砧板", 126, 98, 219, 176),
            ("洋葱", 80, 123, 137, 168),
            ("茄子", 34, 80, 83, 120),
        ],
        [
            ("把洋葱放到砧板上", 2, "on", 1),
            ("Put the eggplant in front of the blue cup.", 3, "front", 0),
        ],
    ),
    (
        "B101_008",
        [
            ("毛巾", 121, 46, 180, 112),
            ("毛巾", 65, 158, 118, 231),
            ("筐", 36, 129, 125, 234),
        ],
        [
            ("把黄色毛巾收进筐中", 0, "inside", 2),
            ("把绿色毛巾放到黄色毛巾左侧", 1, "left", 0),
        ],
    ),
    (
        "B112_007",
        [
            ("蘑菇", 167, 104, 194, 151),
            ("毛巾", 109, 164, 205, 256),
            ("锅", 73, 78, 132, 146),
            ("罐头", 149, 41, 187, 102),
            ("罐头", 179, 64, 216, 115),
        ],
        [
            ("把蘑菇放在毛巾上面", 0, "on", 1),
            ("把最右边的罐头放到锅后面", 4, "behind", 2),
        ],
    ),
    (
        "R007_000",
        [
            ("海绵", 80, 159, 143, 203),
            ("罐子", 150, 31, 174, 76),
            ("袋子", 205, 78, 273, 135),
        ],
        [
            ("把海绵放在绿色袋子的前面", 0, "front", 2),
            ("Put the can to the right of the sponge.", 1, "right", 0),
        ],
    ),
    (
        "R007_002",
        [
            ("海绵", 89, 78, 120, 111),
            ("碗", 170, 50, 215, 82),
            ("易拉罐", 76, 26, 101, 69),
            ("易拉罐", 161, 16, 181, 66),
        ],
        [
            ("麻烦把海绵放入碗里", 0, "inside", 1),
            ("左边那个易拉罐放碗后边", 2, "behind", 1),
        ],
    ),
    (
        "R007_003",
        [
            ("水瓶", 165, 44, 189, 94),
            ("袋子", 125, 108, 228, 192),
            ("袋子", 75, 39, 145, 85),
        ],
        [
            ("把水瓶放到绿色袋子右侧", 0, "right", 2),
            ("Place the blue bag behind the bottle.", 1, "behind", 0),
        ],
    ),
    (
        "R019_000",
        [
            ("瓶子", 46, 83, 90, 146),
            ("橙子", 230, 115, 259, 144),
            ("易拉罐", 173, 51, 214, 81),
        ],
        [("把橙子放到瓶子前边", 1, "front", 0), ("蓝色易拉罐放橙子左边", 2, "left", 1)],
    ),
    (
        "R019_001",
        [
            ("易拉罐", 146, 13, 168, 54),
            ("抽屉", 41, 109, 267, 246),
            ("袋子", 91, 50, 185, 103),
            ("袋子", 190, 50, 259, 94),
        ],
        [
            ("把蓝色的袋子放进打开的抽屉", 3, "inside", 1),
            ("把易拉罐收进抽屉里", 0, "inside", 1),
        ],
    ),
    (
        "R019_004",
        [
            ("碗", 62, 52, 111, 90),
            ("水瓶", 116, 61, 184, 96),
            ("苹果", 211, 65, 247, 105),
            ("抽屉", 7, 119, 232, 256),
        ],
        [
            ("苹果就放碗里", 2, "inside", 0),
            ("Put the bottle inside the open drawer.", 1, "inside", 3),
        ],
    ),
    (
        "D000_001",
        [
            ("杯子", 114, 106, 129, 131),
            ("水槽", 102, 117, 214, 180),
            ("糖果棒", 96, 133, 111, 155),
        ],
        [
            ("请把杯子放进水槽里", 0, "inside", 1),
            ("把糖果棒放到黄色杯子左边", 2, "left", 0),
        ],
    ),
    (
        "D007_001",
        [("易拉罐", 142, 82, 167, 114), ("计算器", 206, 92, 246, 118)],
        [
            ("把易拉罐放在计算器的后边", 0, "behind", 1),
            ("把计算器放到罐子右边", 1, "right", 0),
        ],
    ),
    (
        "D015_001",
        [
            ("碗", 140, 85, 191, 122),
            ("玩具车", 145, 129, 186, 157),
            ("盘子", 193, 105, 230, 135),
        ],
        [
            ("帮忙把红色玩具车放进碗里", 1, "inside", 0),
            ("Set the bowl to the left of the plate.", 0, "left", 2),
        ],
    ),
    (
        "Z073",
        [
            ("托盘", 108, 106, 317, 198),
            ("餐巾", 493, 132, 566, 197),
            ("碗", 166, 112, 261, 170),
            ("勺子", 142, 118, 172, 167),
        ],
        [
            ("用右手把餐巾放到托盘上", 1, "on", 0, "arm2"),
            ("把碗放到餐巾的前方", 2, "front", 1),
        ],
    ),
    (
        "Z075",
        [
            ("面包", 310, 210, 376, 266),
            ("盘子", 113, 197, 211, 257),
            ("叉子", 148, 158, 185, 212),
            ("刀", 196, 161, 225, 224),
        ],
        [
            ("用左臂把面包放到盘子上", 0, "on", 1, "arm1"),
            ("放一下叉子到面包左边", 2, "left", 0),
        ],
    ),
    (
        "Z080",
        [
            ("盘子", 224, 274, 366, 391),
            ("盘子", 353, 261, 492, 371),
            ("叉子", 559, 265, 615, 396),
            ("叉子", 596, 266, 666, 394),
            ("杯子", 445, 219, 494, 271),
            ("杯子", 490, 219, 543, 269),
        ],
        [
            ("把最左边的叉子放到左边的盘子上", 2, "on", 0),
            (
                "Use your right hand to put the rightmost cup on the right plate.",
                5,
                "on",
                1,
                "arm2",
            ),
        ],
    ),
]


def case(data, modes, number, name):
    text, a, r, b, *arm = data
    for ev in modes.values():
        ev["expected"] = {
            "s": ev["objects"][a]["id"],
            "d": ev["objects"][b]["id"],
            "r": r,
            "m": "relation",
        }
        if arm:
            ev["expected"]["arm"] = arm[0]
    return {
        "id": f"{name}{number:03}",
        "text": text,
        "category": r,
        "lang": "en" if text.isascii() else "zh",
        "task": "PickAndPlace",
        "modes": modes,
    }


def real(samples=REAL, prefix="P", exclude=()):
    source = Path(os.environ["B"])
    used = {p.name for p in (R / "single_task/frames").iterdir()} | {
        p.name for p in (PREVIOUS / "round2/frames").iterdir()
    }
    used.update(exclude)
    used.update(read_file_sha(source / "references.jsonl"))
    dataset = []
    for key, annotations, instructions in samples:
        p = source / "data" / (key + ".jpg")
        sha = digest(p.read_bytes())
        meta = read(p.with_suffix(".json"))
        assert meta["sha256"] == sha and sha not in used, key
        used.add(sha)
        with Image.open(p) as image:
            w, h = image.size
        objects = []
        for j, (label, x, y, u, v) in enumerate(annotations):
            assert 0 <= x < u <= w and 0 <= y < v <= h
            box = [round(k * 1000 / d) for k, d in zip((x, y, u, v), (w, h, w, h))]
            objects.append({"id": j + 11, "label": label, "bbox_2d": box})
        for instr in instructions:
            src = {
                "image": str(p),
                "image_sha256": sha,
                "objects": objects,
                "arms": 2 if key.startswith("Z") else 1,
                "source": meta["source"],
                "frame": meta["frame"],
                "photo": key,
            }
            dataset.append(case(instr, {"real": src}, len(dataset) + 1, prefix))
    assert len(dataset) == 2 * len(samples)
    return dataset


def read_file_sha(path):
    import json

    return {json.loads(row)["sha256"] for row in path.read_text().splitlines()}


if __name__ == "__main__":
    data = real()
    freeze(ROOT / "probes/real.json", data)
    print("real", len(data), sum(c["lang"] == "en" for c in data))
