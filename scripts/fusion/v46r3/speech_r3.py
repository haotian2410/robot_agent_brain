"""New, hand-labelled spoken requests. The planner and weights were locked beforehand.

These are written challenges, not user logs. Only the evaluator imports this file.
Each label uses the asset id and explicit fixture index, never the plan prediction.
"""

from collections import Counter
import re
from fixtures46 import Fixtures
from holdout import create
from lock_r3 import R3, checked
from paths46 import B, C, ROOT, read, digest, freeze, lines, dump_jsonl
from robot_agent_brain.scene.colors import ColorResolver


def color(n, shade):
    return dict(
        domain="scene_edit",
        operation="update_properties",
        object_id=n,
        color=ColorResolver.resolve(shade),
    )


def delete(n):
    return dict(domain="scene_edit", operation="remove", object_id=n)


def move(n=8, **kw):
    return dict(domain="scene_edit", operation="move", object_id=n, **kw)


def seal(name, rows):
    def norm(text):
        return re.sub(r"[\W_]+", "", text.casefold())

    train = set(read(R3 / "training/labels.json")) | set(
        read(C / "training.json")["domain"]
    )
    train.update(read(C / "domain_extra.json"))
    train.update(read(B / "heads/training.json")["task"])
    previous = set()
    for f in [
        ROOT / "round2/holdout.jsonl",
        ROOT / "round2/supplement.jsonl",
        ROOT / "development/development.jsonl",
        B / "robot.jsonl",
        *(
            ROOT / f"inputs/{key}.jsonl"
            for key in ["edits", "boundaries", "negative", "history", "memory"]
        ),
    ]:
        previous.update(x["text"] for x in lines(f))
    for file in (R3 / "development").glob("*.json"):
        previous.update(x["text"] for x in read(file))
    words = [norm(row["text"]) for row in rows]
    assert len(set(words)) == len(words), Counter(words).most_common(3)
    overlap = set(words) & set(map(norm, train | previous))
    if overlap:
        raise ValueError(("preexisting wording", overlap))
    dest = ROOT / "inputs" / (name + ".jsonl")
    dump_jsonl(dest, rows)
    info = dict(
        lock=checked(),
        file=digest(dest.read_bytes()),
        count=len(rows),
        distribution=Counter(r["group"] for r in rows),
        languages=Counter(r["lang"] for r in rows),
        overlap=len(overlap),
        scenes={
            r["scene"]: digest(
                (ROOT / "inputs/scenes" / (r["scene"] + ".json")).read_bytes()
            )
            for r in rows
        },
    )
    freeze(R3 / "datasets" / (name + ".json"), info)
    print(
        name,
        info["count"],
        info["distribution"],
        info["languages"],
        len(info["scenes"]),
    )


def spoken(fx):
    statements = []

    def write(group, scene, text, expected):
        statements.append(
            dict(
                id=f"N{len(statements) + 1:03}",
                text=text,
                scene=scene,
                group=group,
                lang="zh" if re.search("[一-鿿]", text) else "en",
                want=expected,
            )
        )

    for i, (aid, shade, region, text) in enumerate(
        [
            (108, None, "right_half", "那个，麻烦在桌子右边加根胡萝卜吧。"),
            (92, "purple", "left_back", "桌面左后角，来一根紫色黄瓜。"),
            (87, None, "left_half", "麻烦往桌面靠左的位置加个西葫芦，谢谢啦。"),
            (96, None, "center", "给桌子正中间添一块生姜就好"),
            (146, "blue", "right_front", "能不能帮忙在工作台右前角建一个蓝色茶杯？"),
            (181, "red", "front_half", "我想把一颗红色的山竹加到桌子前面。"),
            (165, None, "back_half", "桌子后半边先添把餐叉吧"),
            (179, None, "right_back", "劳烦在桌子右下角加个芒果，多谢"),
            (178, "green", "right_half", "想新加个绿色牛油果，位置在桌面右半区。"),
            (183, None, "left_front", "给我在桌面左上角整一个烧杯呗。"),
            (108, "blue", "center", "帮我添根蓝色胡萝卜，桌子中央就行"),
            (180, None, "left_half", "请您在桌面左侧新增一颗橙子。"),
            (92, None, "front_half", "桌面前方加一根黄瓜就可以了。"),
            (155, None, "center", "在台面正中心新加只餐盘，谢谢你"),
            (182, None, "back_half", "工作台后面，麻烦添支移液器"),
            (87, "orange", "right_front", "右上角帮我新建一个橙色的西葫芦吧"),
            (
                92,
                None,
                "center",
                "Could you add one cucumber in the middle of the desk, please?",
            ),
            (
                146,
                "red",
                "left_back",
                "Please add a red tea cup, back left corner of the workbench.",
            ),
            (
                108,
                None,
                "front_half",
                "Can I have a new carrot in the front half of the table?",
            ),
            (
                179,
                "green",
                "right_half",
                "On the right side of the tabletop, add a green mango for me.",
            ),
        ]
    ):
        write(
            "absolute",
            "empty" if i % 2 == 0 else "table",
            text,
            create(aid, shade, region),
        )
    for anchor, a_color, target, shade, rel, text in [
        (92, "blue", 108, "red", "right_of", "蓝色黄瓜的右边，给我加根红色胡萝卜吧"),
        (108, None, 146, None, "near", "我想挨着胡萝卜添只茶杯"),
        (181, None, 92, None, "left_of", "给山竹左边再加根黄瓜，多谢啦"),
        (
            179,
            "yellow",
            87,
            "purple",
            "behind",
            "请帮我在黄色的芒果后方加一个紫色西葫芦。",
        ),
        (146, "blue", 96, None, "front_of", "蓝色茶杯前面加块生姜，麻烦了"),
        (3, None, 183, None, "near", "先在棒球边上给我放个新的烧杯吧"),
        (165, None, 178, "pink", "left_of", "能否帮我在餐叉左侧添一个粉色的牛油果？"),
        (38, "red", 179, "green", "near", "在红色的梨边上新增个绿色的芒果，就行"),
        (155, None, 108, None, "right_of", "加根胡萝卜，就在餐盘右边"),
        (92, None, 181, None, "front_of", "想加个山竹到黄瓜前边。"),
        (179, "red", 146, None, "behind", "红芒果后面，麻烦你添个茶杯，谢谢"),
        (48, "blue", 92, "orange", "left_of", "加个橙色黄瓜，放在蓝色洋葱的左侧。"),
        (10, None, 183, None, "left_of", "紧挨着记号笔的左边，加一个烧杯吧"),
        (96, None, 108, "yellow", "right_of", "请在生姜的右手边添根黄色胡萝卜"),
        (178, None, 87, None, "near", "牛油果旁边我还想新加个西葫芦"),
        (14, None, 146, None, "behind", "在马克杯的正后方加一只茶杯就好"),
        (
            42,
            "yellow",
            92,
            None,
            "left_of",
            "Could you add a cucumber just to the left of the yellow lemon?",
        ),
        (3, None, 108, None, "behind", "Behind the baseball, can you add a carrot?"),
        (
            38,
            "green",
            146,
            "blue",
            "right_of",
            "Add a blue tea cup to the right of the green pear, thanks.",
        ),
        (
            183,
            None,
            181,
            None,
            "near",
            "I'd like to add one mangosteen next to the beaker.",
        ),
    ]:
        w = create(target, shade, ref=8, rel=rel)
        if "紧挨" in text:
            w["touching"] = True
        write("relative", fx.make((anchor, "center", a_color)), text, w)
    pairs = [
        (108, "red", "yellow", 9, "green", "胡萝卜，黄色的那根帮我改成绿色吧。"),
        (87, "purple", "blue", 8, "orange", "把左边的紫色西葫芦改橙就好。"),
        (181, "red", "green", 9, "blue", "能否替我把绿色的山竹刷成蓝色？"),
        (92, "yellow", "red", 8, "purple", "左边那根黄瓜，改紫色。"),
        (179, "red", "green", 8, "#47938C", "那个红芒果帮忙换成 #47938C 吧"),
        (146, "yellow", "green", 9, "pink", "右边的茶杯，涂成粉色就行了。"),
        (178, "pink", "blue", 8, "yellow", "我想让粉色的牛油果变成黄色"),
        (96, "green", "red", 9, "black", "红色生姜改黑，多谢"),
        (183, "blue", "red", 9, "purple", "Make the red beaker purple for me, please."),
        (
            92,
            "blue",
            "red",
            8,
            "#37A2CC",
            "Could you recolor the blue cucumber #37A2CC?",
        ),
        (108, "red", "blue", 8, None, "麻烦把靠左的胡萝卜删一下吧"),
        (146, "yellow", "red", 9, None, "帮我把右边的那只红茶杯删掉，多谢"),
        (181, "yellow", "green", 8, None, "黄色的那颗山竹，给我去掉"),
        (87, "red", "purple", 9, None, "删右边的西葫芦就好"),
        (179, "red", "blue", 8, None, "把桌上红色的芒果删了吧，谢谢你啦"),
        (92, "orange", "purple", 9, None, "黄瓜里紫色那根删掉就行。"),
        (178, "pink", "black", 8, None, "给我删一下粉色牛油果吧"),
        (183, "green", "yellow", 9, None, "请您去掉最右边那个烧杯。"),
        (146, "red", "blue", 8, None, "Just delete the leftmost tea cup, please."),
        (
            108,
            "yellow",
            "blue",
            9,
            None,
            "Please remove the blue carrot from the table for me.",
        ),
    ]
    for a, c, d, n, shade, t in pairs:
        w = color(n, shade) if shade else delete(n)
        write(
            "color" if shade else "remove",
            fx.make((a, "left_half", c), (a, "right_half", d)),
            t,
            w,
        )
    for aid, region, text in [
        (87, "right_back", "把西葫芦挪到桌子右后角就行啦"),
        (92, "front_half", "黄瓜给我移到桌子前半边吧"),
        (108, "left_half", "胡萝卜能帮我挪到桌子左侧吗？"),
        (181, "left_front", "麻烦把山竹移到工作台左上方，辛苦了"),
        (146, "center", "想把茶杯移到桌面正中央"),
        (183, "right_front", "请您把烧杯挪到桌子右前方去"),
        (179, "right_half", "把芒果移到桌面的右边就好"),
        (178, "left_back", "给牛油果挪个位置，挪到桌面左下角"),
        (96, "front_half", "我想把生姜移到桌面最前侧"),
        (87, "center", "这个西葫芦麻烦移到台面居中，谢谢"),
        (165, "back_half", "劳驾，把餐叉挪桌子后边去。"),
        (181, "right_half", "把山竹往桌面右半区移一下"),
        (146, "left_front", "能帮忙把茶杯移动至桌面左前角吗？"),
        (184, "left_half", "麻烦把锥形瓶移到桌子偏左的位置"),
        (108, "center", "胡萝卜，挪到桌面中央。"),
        (182, "right_back", "我想把移液器挪到桌面右下方"),
        (146, "back_half", "Slide the tea cup to the back half of the table, please."),
        (
            108,
            "left_front",
            "Would you move the carrot to the top left corner of the desk?",
        ),
        (179, "center", "Please shift the mango to the very center of the tabletop."),
        (
            92,
            "right_half",
            "Move the cucumber over to the right side of the table, thanks.",
        ),
    ]:
        initial = (
            "left_half"
            if region.startswith("right") or region == "center"
            else "right_half"
        )
        write("move_absolute", fx.make((aid, initial, None)), text, move(region=region))
    for src, shade, anchor, rel, text in [
        (92, "blue", 179, "left_of", "麻烦把蓝色那根黄瓜挪到芒果左边去"),
        (108, None, 183, "right_of", "把胡萝卜移到烧杯的右边，辛苦你了"),
        (146, None, 181, "front_of", "能否帮我把茶杯移到山竹前边？"),
        (178, None, 96, "near", "牛油果帮我挪到生姜旁边吧"),
        (181, "green", 87, "behind", "麻烦你把绿色的山竹挪到西葫芦的正后方"),
        (184, None, 92, "right_of", "请把锥形瓶移到黄瓜右侧就好。"),
        (179, None, 146, "left_of", "芒果，移到茶杯左侧。"),
        (87, None, 179, "front_of", "把西葫芦挪到芒果正前面，谢谢啦。"),
        (
            146,
            "green",
            108,
            "near",
            "Shift the green tea cup next to the carrot, please.",
        ),
        (
            181,
            None,
            92,
            "behind",
            "Can you move the mangosteen behind the cucumber for me?",
        ),
    ]:
        start = "left_back" if rel == "right_of" else "right_front"
        write(
            "move_relative",
            fx.make((anchor, "center", None), (src, start, shade)),
            text,
            move(9, reference=8, relation=rel),
        )
    for aid, dx, dy, text in [
        (96, -0.08, 0, "生姜给我向左移八厘米吧"),
        (92, 0, 0.03, "麻烦把黄瓜往前挪3公分。"),
        (108, 0.045, 0, "把胡萝卜朝右边平移45毫米"),
        (146, 0, -0.09, "请把茶杯往后面挪九厘米，谢谢"),
        (179, 0.10, 0, "芒果往东移动 0.1 米就行。"),
        (183, 0, -0.07, "把烧杯向后挪一下，七厘米"),
        (178, 0.12, 0, "能不能帮我把牛油果向右移十二厘米？"),
        (87, -0.05, 0, "西葫芦左移五厘米"),
        (92, 0.06, 0, "Could you slide the cucumber 60 mm to the right?"),
        (108, -0.09, 0, "Shift the carrot left by nine centimeters, thanks."),
    ]:
        write("translation", fx.make((aid, "center", None)), text, move(delta=[dx, dy]))
    for action, items in [
        (
            "add",
            [
                (108, 8, -9, "桌子上加根胡萝卜，世界坐标 X=8厘米、Y=-9厘米。"),
                (92, -15, 6, "给我在世界坐标系 X=-150毫米，Y=6厘米 加个黄瓜。"),
                (179, 12, 9, "在世界坐标 Y=9 cm X=12 cm 处新建个芒果"),
                (87, -5, 14, "劳烦在世界坐标 (-5,14) 厘米处添加一个西葫芦。"),
                (181, -7, -6, "我想在世界坐标 x=-0.07米，y=-0.06米 加个山竹"),
                (96, 11, 12, "添一块生姜，世界坐标 X=11cm，Y=120mm。"),
                (178, -6, 13, "请在桌面全局坐标 x=-6厘米 y=13厘米的位置新增一个牛油果"),
                (146, 10, -4, "给我加只茶杯吧，世界坐标（10，-4）厘米"),
                (183, 9, 6, "Create a beaker at world (9, 6) cm, please."),
                (179, -8, 14, "Please add a mango at world y=140 mm, x=-80 mm."),
            ],
        ),
        (
            "move",
            [
                (181, -11, 7, "把山竹移到世界坐标 x=-11厘米，y=7厘米，谢谢"),
                (108, 12, -10, "麻烦把胡萝卜挪到世界坐标 (12,-10) 厘米。"),
                (146, 14, 3, "茶杯，移到世界坐标 Y=3厘米 X=14厘米 的位置。"),
                (179, -15, -4, "把芒果挪到世界坐标系 x=-150毫米、y=-40毫米处"),
                (87, 9, 10, "我想把西葫芦移到世界坐标 X=0.09米，Y=0.10米。"),
                (92, -13, 7, "能帮我把黄瓜挪到世界坐标 x=-13厘米，y=7厘米吗？"),
                (183, 11, 5, "把烧杯挪到桌面世界坐标 X=11cm Y=5cm 去。"),
                (96, 4, -6, "把生姜移至世界坐标（4，-6）厘米就行了。"),
                (146, 8, 12, "Move the tea cup to world X=8 cm, Y=12 cm, please."),
                (178, -12, -8, "Could you shift the avocado to world (-12, -8) cm?"),
            ],
        ),
    ]:
        for aid, x, y, text in items:
            w = create(aid) if action == "add" else move()
            w.update(x_cm=x, y_cm=y)
            write(
                "absolute_metric" if action == "add" else "move_metric",
                "table" if action == "add" else fx.make((aid, "center", None)),
                text,
                w,
            )
    assert len(statements) == 120
    return statements


if __name__ == "__main__":
    checked()
    fx = Fixtures()
    try:
        seal("spoken", spoken(fx))
    finally:
        fx.close()
