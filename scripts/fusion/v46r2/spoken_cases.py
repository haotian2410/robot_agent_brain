"""Manually composed, supplementary wording stress test after the main freeze.

The first column is only a scene fixture key, reusing snapshots for different requests.
Unlike the 260 fixed conditions these are individually worded, with no template loops.
This is not a sample of user traffic. Nothing here can be imported by either planner.
"""

from collections import Counter
import re

from holdout import create
from locked_r2 import R2, ROOT, checked
from paths46 import read, lines, freeze, digest, dump_jsonl, B, C


def paint(target, color):
    return dict(domain="scene_edit", operation="update_properties", object_id=target, color=color)


def delete(target):
    return dict(domain="scene_edit", operation="remove", object_id=target)


# Include postposed conditions, color/role permutations, punctuation,
# omitted classifiers, determiner changes, and requests in question form.
ITEMS = [
    ("empty", "桌子正中央，给我加颗柠檬。", create(42, z="center")),
    ("table", "我想在桌子后半区添一把木勺", create(37, z="back_half")),
    ("table", "能帮我在桌子的左前方新建一个烧杯吗？", create(183, z="left_front")),
    ("empty", "麻烦你了，在桌面右边加个芒果吧。", create(179, z="right_half")),
    ("table", "请加一个玩具小汽车，位置在桌子的左边", create(60, z="left_half")),
    ("empty", "新建个锥形瓶到桌面前半边", create(184, z="front_half")),
    ("table", "给桌上加个紫色的西红柿，居中就好", create(56, "purple", "center")),
    ("table", "桌子右后角帮我再加一根苦瓜", create(57, z="right_back")),
    ("empty", "Can you create a mango on the left side of the desk?", create(179, z="left_half")),
    (
        "table",
        "I would like to add a blue pear in the center of the table.",
        create(38, "blue", "center"),
    ),
    (51, "手摇铃后边，帮忙加个洋葱。", create(48, ref=8, rel="behind")),
    (57, "麻烦在胶带旁边新建一个梨，可以吗？", create(38, ref=8, rel="near")),
    (73, "给易拉罐左边添上个牛油果吧", create(178, ref=8, rel="left_of")),
    (61, "在红色西兰花右边新建一个绿色的梨。", create(38, "green", ref=9, rel="right_of")),
    (69, "贴着黄色洋葱的左侧新增一个烧杯。", create(183, ref=8, rel="left_of") | dict(touching=True)),
    (78, "加个西红柿到糖盒前面，谢谢", create(56, ref=8, rel="front_of")),
    (86, "我要一个新柠檬，加在紫色苦瓜旁边。", create(42, ref=9, rel="near")),
    (53, "能不能先在魔方右侧加个玩具小汽车", create(60, ref=8, rel="right_of")),
    (73, "Just behind the can, please add a green mango.", create(179, "green", ref=8, rel="behind")),
    (
        69,
        "Could you add a purple lemon to the right of the onion painted green?",
        create(42, "purple", ref=9, rel="right_of"),
    ),
    ("empty", "先给桌面加个空篮子吧。", create(12, state="empty")),
    (57, "给胶带左侧创建一个空马克杯", create(14, ref=8, rel="left_of", state="empty")),
    ("table", "想在桌面的左边添个空的木箱。", create(33, z="left_half", state="empty")),
    ("empty", "新增一只空的锅，谢谢。", create(61, state="empty")),
    (
        "table",
        "Please add an empty tray on the right half of the table.",
        create(17, z="right_half", state="empty"),
    ),
    (121, "牛油果改蓝就行。", paint(8, "#0000FF")),
    (132, "请给左边那颗洋葱换个颜色，换成红色。", paint(9, "#FF0000")),
    (122, "请把芒果的颜色换为 #3298AD。", paint(8, "#3298AD")),
    (124, "那个烧杯，麻烦改成红色", paint(8, "#FF0000")),
    (141, "帮忙把绿色那颗梨改一下，改成橙色", paint(8, "#FFA500")),
    (148, "把紫色西兰花涂黄吧", paint(9, "#FFFF00")),
    (136, "最右边的牛油果给我改成白色", paint(9, "#FFFFFF")),
    (150, "把绿色木雕大象的颜色改为黑色，谢谢。", paint(9, "#000000")),
    (132, "Please make the onion on the left purple.", paint(9, "#800080")),
    (127, "Change the color of the lemon to #5876BD.", paint(8, "#5876BD")),
    (150, "删掉木雕大象里绿色的那只。", delete(9)),
    (69, "把黄色的洋葱给删了吧", delete(8)),
    (155, "手摇铃不要了，麻烦删掉。", delete(8)),
    (136, "去掉桌上最左边的牛油果", delete(8)),
    (141, "Could you remove just the green pear from the scene?", delete(8)),
]


def make():
    parent = checked()
    src = lines(R2 / "holdout.jsonl")

    def norm(v):
        return re.sub(r"[\W_]+", "", v.casefold())

    training = set.union(
        *[
            set(d)
            for d in [
                read(R2 / "training/labels.json"),
                read(C / "training.json")["domain"],
                read(C / "domain_extra.json"),
                read(B / "heads/training.json")["task"],
            ]
        ]
    )
    previous = set(
        r["text"]
        for r in [
            *src,
            *read(R2 / "dev/current.json"),
            *lines(B / "robot.jsonl"),
            *lines(ROOT / "development.jsonl"),
            *read(R2 / "probes/contrast.json"),
        ]
    )
    for k in ("edits", "negative", "boundaries", "history", "memory"):
        previous.update(x["text"] for x in lines(ROOT / "inputs" / (k + ".jsonl")))
    old = set(map(norm, training | previous))
    new = [norm(row[1]) for row in ITEMS]
    assert len(ITEMS) == len(set(new)) == 40
    assert not old.intersection(new), old.intersection(new)
    rows = []
    for i, (sc, txt, want) in enumerate(ITEMS):
        scene = src[sc - 1]["scene"] if isinstance(sc, int) else sc
        typ = (
            "absolute"
            if i < 10
            else "relative"
            if i < 20
            else "initial_state"
            if i < 25
            else "color"
            if i < 35
            else "remove"
        )
        rows.append(
            dict(
                id=f"W{i + 1:03d}",
                group=typ,
                lang=("en" if txt.isascii() else "zh"),
                scene=scene,
                text=txt,
                want=want,
            )
        )
    verify = dict(
        count=len(rows),
        language=dict(Counter(r["lang"] for r in rows)),
        revision=parent,
        corpus=digest(rows),
        scenes={r["scene"]: digest(read(ROOT / "inputs/scenes" / (r["scene"] + ".json"))) for r in rows},
    )
    assert verify["language"] == {"zh": 32, "en": 8}
    freeze(R2 / "supplement.json", verify)
    dump_jsonl(R2 / "supplement.jsonl", rows)
    print(verify["corpus"], verify["language"])
    return rows


if __name__ == "__main__":
    make()
