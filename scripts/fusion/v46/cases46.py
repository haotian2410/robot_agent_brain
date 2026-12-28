"""Labeled fixtures, never imported by a planner. Data and ID order differ by family."""

from robot_agent_brain.scene.colors import ColorResolver

# asset IDs are labels in the oracle only. Every source object is created with a
# specific OLS metadata key before any user utterance is evaluated.
ASSETS = {
    1: ("苹果", "apple"),
    2: ("香蕉", "banana"),
    3: ("棒球", "baseball"),
    7: ("螺丝刀", "screwdriver"),
    10: ("记号笔", "marker"),
    14: ("杯子", "mug"),
    15: ("魔方", "cube"),
    16: ("手摇铃", "school bell"),
    19: ("糖盒", "sugar box"),
    21: ("试管", "test tube"),
    26: ("易拉罐", "can"),
    30: ("塑料瓶", "bottle"),
    34: ("餐叉", "fork"),
    38: ("梨", "pear"),
    41: ("白桃", "peach"),
    42: ("柠檬", "lemon"),
    48: ("洋葱", "onion"),
    55: ("茄子", "eggplant"),
    56: ("西红柿", "tomato"),
    58: ("西兰花", "broccoli"),
    60: ("玩具小汽车", "toy car"),
}
COLORS = [
    ("红色", "red"),
    ("蓝色", "blue"),
    ("橙色", "orange"),
    ("绿色", "green"),
    ("紫色", "purple"),
    ("黄色", "yellow"),
]
REGIONS = [
    ("左侧", "left", "left_half"),
    ("右边", "right", "right_half"),
    ("前方", "front", "front_half"),
    ("后面", "back", "back_half"),
    ("左上角", "upper left corner", "left_front"),
    ("右下角", "lower right corner", "right_back"),
    ("左后方", "back left", "left_back"),
    ("右前方", "front right", "right_front"),
]
DIRECTIONS = [
    ("左边", "to the left of", "left_of"),
    ("右侧", "to the right of", "right_of"),
    ("前面", "in front of", "front_of"),
    ("后方", "behind", "behind"),
    ("旁边", "next to", "near"),
]


def target(fx, k, i, kind):
    a = ASSETS[k]
    hue, hue_en = COLORS[i % 6]
    alt, alt_en = COLORS[(i + 1) % 6]
    left = i % 2 == 0
    side, side_en = ("左", "left") if left else ("右", "right")
    hs = "left_half" if left else "right_half"
    oside = "right_half" if left else "left_half"
    obj = (k, hs, hue_en)
    other = (k if kind != 0 else (2 if k != 2 else 1), oside, alt_en)
    # Neither extremum nor color choice can be solved by selecting the first ID.
    swap = (i // 2) % 2 == 0
    ids = 9 if swap else 8
    scene = fx.make(*((other, obj) if swap else (obj, other)))
    return scene, ids, a, hue, hue_en, side, side_en


def edits(fx):
    rows = []

    def emit(label, text, op, scene, **params):
        rows.append(
            dict(
                id=f"E{len(rows) + 1:03}",
                group=label,
                text=text,
                scene=scene,
                lang="zh" if any("\u4e00" <= x <= "\u9fff" for x in text) else "en",
                want=dict(domain="scene_edit", operation=op, **params),
            )
        )

    assets = [1, 2, 3, 7, 10, 14, 15, 16, 19, 21, 26, 30, 34, 38, 41, 42]
    paint = [1, 2, 38, 41, 42, 48, 55, 56, 58, 60]
    for i in range(100):
        en = i % 5 == 4
        style = i // 10
        k = (
            paint[(i * 3 + style) % 10]
            if style in (1, 4, 7, 8, 9)
            else assets[(i * 3 + style) % len(assets)]
        )
        a, x = ASSETS[k]
        c, u = COLORS[(i + 1) % 6]
        b, y = COLORS[(i + 3) % 6]
        r, z, zone = REGIONS[(i + style) % 8]
        rel, pre, edge = DIRECTIONS[(i + i // 5 + style) % 5]
        ref = 1 if k != 1 else 2
        n, w = ASSETS[ref]
        source = "empty" if i % 3 else "table"
        expected = dict(asset=k, color=None, region=None, reference="table", relation="on")
        if style in (1, 4, 7, 8, 9):
            expected["color"] = ColorResolver.resolve(u)
        if style in (2, 3, 4):
            expected["region"] = zone
        if style == 5:
            expected["region"] = "center"
        if style >= 6:
            source = fx.make((ref, "center", y))
            expected.update(reference=8, relation=edge)
        phrase = [
            (f"请给我加个{a}吧", f"Could you add a {x} for me?"),
            (f"帮忙新增一件{c}的{a}", f"Please create one {u} {x} for me."),
            (f"在桌子{r}加一个{a}吧", f"Add a {x} at the {z} of the table."),
            (f"把一个{a}添加到桌面{r}", f"On the table at the {z}, create a {x}."),
            (f"桌面{r}帮我加一个{c}{a}", f"Add a {u} {x} at the {z} of the desk, please."),
            (f"桌面正中间放一个新的{a}", f"Create a {x} in the middle of the table, please."),
            (f"在{n}的{rel}添加一个{a}吧", f"Add a {x} {pre} the {w}, please."),
            (f"麻烦在{b}{n}{rel}加个{c}的{a}", f"Please add a {u} {x} {pre} the {y} {w}."),
            (f"在{n}{rel}新建一个{c}{a}", f"Create one {u} {x} {pre} the {w} for me."),
            (f"给我在{b}的{n}的{rel}增加一个{c}{a}", f"I'd like a new {u} {x} {pre} the {y} {w}."),
        ][style][en]
        emit("add", phrase, "add", source, **expected)
    for group, op in [("remove", "remove"), ("color", "update_properties")]:
        for i in range(60):
            en = i % 5 == 4
            style = i // 10
            k = (assets if op == "remove" else paint)[
                (i * 3 + style) % (len(assets) if op == "remove" else len(paint))
            ]
            scene, oid, (a, x), old, u, side, h = target(fx, k, i, style)
            col, v = COLORS[(i + 3) % 6]
            rgb = f"#{(i * 167129 + 0x412321) % 0xFFFFFF:06X}"
            if op == "remove":
                phrase = [
                    (f"请把桌上的{a}删除", f"Take the {x} out of the scene by deleting it."),
                    (f"麻烦把{old}的{a}删除", f"Please remove the {u} {x} from the scene."),
                    (f"把{side}边那一个{a}删去吧", f"Delete the {x} on the {h}, please."),
                    (f"请移除{side}侧的{old}{a}", f"Remove the {u} {x} on the {h}."),
                    (f"{old}{a}帮我删掉吧", f"Could you delete the {u} {x}?"),
                    (f"把最{side}侧的{a}从场景里移除", f"Please erase the {h}most {x}."),
                ][style][en]
                emit(group, phrase, op, scene, object_id=oid, asset=k)
            else:
                new = rgb if style in (2, 5) else v
                phrase = [
                    (f"请把桌上的{a}改为{col}", f"Please make the {x} {v}."),
                    (f"麻烦把{old}的{a}换成{col}", f"Recolor the {u} {x} in {v}."),
                    (f"把{side}边的{a}颜色改为{rgb}", f"Set the color of the {x} on the {h} to {rgb}."),
                    (f"帮我把{side}侧那个{old}{a}改成{col}", f"Paint the {h} {u} {x} {v}, please."),
                    (f"把{old}{a}的颜色调成{col}吧", f"Change the color of the {u} {x} to {v}."),
                    (f"将最{side}边那个{a}改成{rgb}", f"Recolor the {h}most {x} {rgb}."),
                ][style][en]
                emit(group, phrase, op, scene, object_id=oid, asset=k, color=ColorResolver.resolve(new))
    return rows


def dev(fx):
    out = []
    for i, k in enumerate([55, 56, 48, 58, 60, 55, 56, 48, 58, 60] * 3):
        stage = i // 10
        scene, oid, (a, x), old, u, side, h = target(fx, k, i, stage)
        col, v = COLORS[(i + 4) % 6]
        r, z, zone = REGIONS[(i + 2) % 8]
        rel, pre, edge = DIRECTIONS[(i + stage) % 5]
        en = i % 5 == 4

        def add(op, txt, before, **kw):
            out.append(
                dict(
                    id=f"T{len(out) + 1:03}",
                    text=txt,
                    scene=before,
                    group="development",
                    lang="en" if en else "zh",
                    want=dict(operation=op, domain="scene_edit", asset=k, **kw),
                )
            )

        src = fx.make((42, "center", "yellow")) if stage == 2 else ("empty" if stage == 0 else "table")
        phrase = [
            (f"麻烦加一个{a}", f"Can you add a {x}?"),
            (f"请在台面{r}生成一个{col}的{a}", f"Create a {v} {x} at the {z} of the table."),
            (f"在黄色柠檬的{rel}加一个{col}的{a}吧", f"Create a {v} {x} {pre} the yellow lemon."),
        ][stage][en]
        add(
            "add",
            phrase,
            src,
            color=ColorResolver.resolve(v) if stage else None,
            reference=8 if stage == 2 else "table",
            relation=edge if stage == 2 else "on",
            region=zone if stage == 1 else None,
        )
        phrase = [
            (f"帮我去掉桌上的{a}", f"Remove the {x} please."),
            (f"删掉{side}侧那个{old}的{a}", f"Erase the {u} {x} on the {h}."),
            (f"删除最{side}边的{a}吧", f"Delete that {h}most {x}."),
        ][stage][en]
        add("remove", phrase, scene, object_id=oid)
        new = f"#{i * 31443 + 0x441623:06X}" if stage == 2 else v
        phrase = [
            (f"把{a}涂为{col}", f"Paint the {x} in {v}."),
            (f"将{old}的{a}改为{col}吧", f"Make the {u} {x} {v} please."),
            (f"把{side}侧{a}的颜色设置为{new}", f"Change the {h} {x} to {new}."),
        ][stage][en]
        add("update_properties", phrase, scene, object_id=oid, color=ColorResolver.resolve(new))
    return out
