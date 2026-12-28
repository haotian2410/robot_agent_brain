"""New static tabletop fixtures, visually reviewed before running either planner."""

import random
from copy import deepcopy

from cases_render import Fixture
from shared45 import digest, freeze, read

from grounding.samples import case
from grounding.workspace import PREVIOUS, ROOT

# Six adjustable tabletop positions, with translated and swapped viewpoints.
ASSETS = {
    "A": (1, "apple", "苹果", "red", 0.0375, 1, ()),
    "B": (2, "banana", "香蕉", "yellow", 0.0175, 1, ()),
    "P": (39, "plate", "盘子", "white", 0, 1, ("餐盘", "碟子", "dish")),
    "W": (36, "bowl", "碗", "white", 0, 1.5, ("小碗",)),
    "M": (23, "mug", "马克杯", "blue", 0, 1, ("杯子", "水杯", "cup")),
    "J": (24, "mug", "马克杯", "yellow", 0, 1, ("杯子", "水杯", "cup")),
    "S": (37, "spoon", "勺子", "brown", 0, 0.7, ("汤匙", "木勺")),
    "F": (34, "fork", "叉子", "gray", 0, 1, ("餐叉",)),
    "V": (12, "basket", "篮子", "orange", 0, 0.8, ("篮筐", "筐", "收纳篮")),
    "T": (17, "tray", "托盘", "white", 0, 0.71, ()),
    "L": (42, "lemon", "柠檬", "yellow", 0, 1.2, ()),
    "R": (38, "pear", "梨", "green", 0, 1.4, ("梨子",)),
    "K": (71, "wrench", "扳手", "gray", 0, 0.88, ()),
    "I": (7, "screwdriver", "螺丝刀", "red", 0.0174, 1, ("起子",)),
    "Y": (13, "screwdriver", "螺丝刀", "blue", 0.0174, 1, ("起子",)),
    "H": (10, "marker", "记号笔", "black", 0.0095, 1.2, ("笔", "马克笔", "pen")),
    "C": (26, "can", "易拉罐", "red", 0, 1, ("罐子", "饮料罐")),
    "U": (50, "mouse", "鼠标", "white", 0, 1, ()),
    "X": (15, "cube", "魔方", "orange", 0.03, 1.1, ("方块",)),
    "Z": (60, "car", "玩具车", "blue", 0, 1.45, ("小车", "toy car")),
    "G": (3, "ball", "球", "orange", 0.037, 1.15, ("棒球",)),
    "D": (93, "cutting board", "砧板", "brown", 0, 0.69, ("菜板", "切菜板")),
    "N": (None, "bottle", "瓶子", "green", 0, 1, ("水瓶",)),
}
# Index zero is always the table. Truth object ids are randomized.
SCENES = [
    (
        [
            ("B", -0.31, 0.06, 54),
            ("P", 0.22, 0.04, 0),
            ("L", 0, -0.12, 6),
            ("M", -0.02, 0.17, 60),
        ],
        [
            ("用右手把柠檬放在盘子上", 3, "on", 2, "arm2"),
            ("香蕉放杯子后面吧", 1, "behind", 4),
            ("把杯子摆到香蕉前边", 4, "front", 1),
            ("Place the lemon to the right of the mug.", 3, "right", 4),
        ],
    ),
    (
        [
            ("T", -0.21, 0, 90),
            ("K", 0.06, 0.115, 18),
            ("I", 0.24, 0.05, 12),
            ("Y", 0.37, -0.04, 8),
        ],
        [
            ("扳手放到托盘里", 2, "inside", 1),
            ("把蓝色螺丝刀放到红色的左边", 4, "left", 3),
            ("请用左臂把右边那把螺丝刀放进托盘", 4, "inside", 1, "arm1"),
            ("Put the wrench behind the blue screwdriver.", 2, "behind", 4),
        ],
    ),
    (
        [
            ("M", -0.29, 0.08, -50),
            ("J", 0.28, -0.05, 70),
            ("P", 0.02, 0.11, 0),
            ("F", -0.10, -0.15, 80),
        ],
        [
            ("把餐叉放在两个杯子中左边那个的右边", 4, "right", 1),
            ("请把黄杯子放到白盘子上", 2, "on", 3),
            ("右手把左边的杯子叠在盘子上", 1, "on", 3, "arm2"),
            ("Put the fork in front of the yellow cup.", 4, "front", 2),
        ],
    ),
    (
        [
            ("V", 0.23, 0.15, 22),
            ("A", -0.25, -0.12, -3),
            ("R", -0.01, -0.14, 0),
            ("B", -0.24, 0.15, 78),
        ],
        [
            ("帮我把梨子放进篮筐", 3, "inside", 1),
            ("把红苹果放到香蕉左侧", 2, "left", 4),
            ("香蕉放进那个橙色篮子里", 4, "inside", 1),
            ("Drop the apple into the basket.", 2, "inside", 1),
        ],
    ),
    (
        [
            ("H", -0.24, 0.06, 35),
            ("H", -0.03, -0.11, 53),
            ("U", 0.26, -0.10, 24),
            ("X", 0.115, 0.162, -13),
        ],
        [
            ("右边的记号笔放在鼠标后面", 2, "behind", 3),
            ("把魔方放在左边那支笔的左侧", 4, "left", 1),
            ("把右手边的笔放到另一支笔前方", 2, "front", 1),
            ("Set the mouse to the right of the cube.", 3, "right", 4),
        ],
    ),
    (
        [
            ("D", -0.17, 0.00, 12),
            ("L", 0.13, -0.15, -60),
            ("S", 0.33, 0, 17),
            ("W", 0.115, 0.131, 0),
        ],
        [
            ("柠檬搁碗里就行", 2, "inside", 4),
            ("把勺子放在砧板上", 3, "on", 1),
            ("把碗放到木勺左手边", 4, "left", 3),
            ("把柠檬放在白碗附近", 2, "near", 4),
        ],
    ),
    (
        [
            ("Z", -0.27, 0.141, 110),
            ("G", 0.13, 0.11, 0),
            ("T", 0.22, -0.13, 90),
            ("X", -0.29, -0.151, 12),
        ],
        [
            ("把小车放进托盘里", 1, "inside", 3),
            ("请把魔方放到球的前方", 4, "front", 2),
            ("橙色球就放在玩具车旁边", 2, "near", 1),
            ("Place the ball on the tray.", 2, "on", 3),
        ],
    ),
    (
        [
            ("N", -0.36, 0.023, 0),
            ("N", 0.17, 0.15, 0),
            ("C", -0.014, -0.09, 0),
            ("W", 0.345, -0.11, 0),
        ],
        [
            ("左手把红色罐子放到右边的水瓶后方", 3, "behind", 2, "arm1"),
            ("把左边的瓶子摆在碗右边", 1, "right", 4),
            ("把易拉罐放到左侧瓶子附近", 3, "near", 1),
            ("Put the rightmost bottle behind the can.", 2, "behind", 3),
        ],
    ),
    (
        [
            ("P", -0.245, 0.01, 0),
            ("P", 0.224, 0.06, 0),
            ("R", -0.02, 0.17, 15),
            ("A", -0.002, -0.142, 0),
        ],
        [
            ("帮我把苹果放到右手边的盘子上", 4, "on", 2),
            ("请把梨放在苹果左手边", 3, "left", 4),
            ("左边盘子叠到右边盘子上", 1, "on", 2),
            ("Put the pear on the plate on the left.", 3, "on", 1),
        ],
    ),
    (
        [
            ("F", -0.31, -0.03, -20),
            ("S", -0.11, 0.043, 25),
            ("M", 0.192, -0.146, 0),
            ("W", 0.24, 0.115, 0),
        ],
        [
            ("碗前面放上勺子", 2, "front", 4),
            ("右手把水杯摆在叉子的左边", 3, "left", 1, "arm2"),
            ("把勺子放杯子右方", 2, "right", 3),
            ("Set the fork beside the bowl.", 1, "near", 4),
        ],
    ),
    (
        [
            ("C", -0.304, 0.075, 0),
            ("A", -0.176, -0.148, 0),
            ("J", 0.041, 0.095, 0),
            ("T", 0.295, -0.07, -5),
        ],
        [
            ("把罐子放到托盘上面", 1, "on", 4),
            ("用左手把苹果放在杯子后头", 2, "behind", 3, "arm1"),
            ("请把黄色马克杯放进托盘里", 3, "inside", 4),
            ("把苹果放到红色易拉罐的右边", 2, "right", 1),
        ],
    ),
    (
        [
            ("X", -0.228, 0.129, -27),
            ("H", -0.28, -0.11, 55),
            ("Z", 0.187, -0.082, 108),
            ("G", 0.242, 0.111, 1),
        ],
        [
            ("用右臂把马克笔放在球的后面", 2, "behind", 4, "arm2"),
            ("把小车放到魔方左侧", 3, "left", 1),
            ("黑色的笔放小车前方", 2, "front", 3),
            ("Put the ball to the right of the marker.", 4, "right", 2),
        ],
    ),
]


def render():
    folder = ROOT / "probes/sim"
    rng = random.Random(40572)
    data = []
    seen = {p.name for p in (PREVIOUS / "round2/frames").iterdir()}
    for i, (items, pairs) in enumerate(SCENES, 1):
        name = f"new-{i:02}"
        t = Fixture(200 + i, name, 2)
        for ident, (code, x, y, angle) in zip(
            rng.sample(range(3, 65), len(items)), items
        ):
            mid, kind, label, col, z, size, aliases = ASSETS[code]
            t.start(
                ident,
                kind,
                label,
                col,
                *aliases,
                **({"support": "surface"} if code in ["P", "D", "T"] else {}),
            )
            if mid is None:
                t.bottle(x, y)
            else:
                t.mesh(mid, (x, y), z, angle, size)
        path = folder / name
        if not (path / "scene.json").exists():
            t.save(folder)
        objects = read(path / "reference.json")
        assert [i["id"] for i in objects] == list(t.objects.keys())
        photo = path / "screenshot.png"
        sha = digest(photo.read_bytes())
        assert sha not in seen
        seen.add(sha)
        base = {
            "image": str(photo),
            "image_sha256": sha,
            "scene_path": str(path / "scene.json"),
            "scene_id": t.scene_id,
            "arms": t.arms,
            "objects": objects,
            "photo": name,
            "source": "MuJoCo / isolated static scene",
        }
        for pair in pairs:
            data.append(
                case(
                    pair,
                    {"sim_vision": deepcopy(base), "sim_truth": deepcopy(base)},
                    len(data) + 1,
                    "S",
                )
            )
    assert len(data) == 48
    freeze(ROOT / "probes/sim.json", data)
    print("sim", len(data), sum(c["lang"] == "en" for c in data))


if __name__ == "__main__":
    render()
