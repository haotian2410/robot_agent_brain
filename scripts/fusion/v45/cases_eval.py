"""Independently labelled, bilingual single Task evaluation, with same-frame evidence.

Stable references in this file are grader only. No candidate calls or labels read.
A paired row is semantic rather than geometrically identical across modes.
"""

import json
import re
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

from cases45 import (
    PLACE,
    ROOT,
    SOURCE,
    P,
    S,
    apple,
    freeze,
    make,
    o,
    photo,
    sim,
    simframe,
    table,
)


def catalog(folder):
    for frame in sorted((folder / "fixtures").glob("*/screenshot.png")):
        refs = json.loads(frame.with_name("reference.json").read_text())
        S[frame.parent.name] = simframe(frame, refs)
    for i in (10, 12):
        S[i] = sim(
            i,
            [
                table(),
                o(
                    9,
                    "cabinet",
                    "柜子",
                    [0, 0, 487, 572] if i == 12 else [0, 0, 426, 468],
                    "brown",
                    "柜门",
                    "木柜",
                    "cupboard",
                    open_state="open" if i == 12 else "closed",
                ),
                apple([663, 618, 718, 688]),
                o(8, "box", "糖盒", [771, 375, 891, 455]),
            ],
        )
    path = (
        ROOT
        / "var/fusion-v2/20261220-1512/projected/batch-20261221-020024-48162b86/sessions/photo-semantics-047/turns/0001/screenshot.png"
    )
    plate_frame = (
        ROOT
        / "var/fusion-v2/20261220-1512/projected/batch-20261221-020024-48162b86/sessions/photo-semantics-072/turns/0001/screenshot.png"
    )
    S["plate"] = simframe(
        plate_frame,
        [
            table(),
            apple([474, 447, 526, 520]),
            o(9, "fork", "叉子", [359, 198, 474, 229]),
            o(10, "plate", "盘子", [700, 200, 824, 353], "white", "餐盘"),
        ],
    )
    S["produce"] = simframe(
        path,
        S[24]["objects"]
        + [
            o(11, "banana", "香蕉", [737, 744, 864, 819], "yellow"),
            o(12, "broccoli", "西兰花", [268, 647, 402, 812], "green"),
        ],
    )
    P[1] = photo(
        1,
        [
            table([131, 348, 1000, 1000]),
            o(1 + 2, "pen", "笔", [334, 601, 359, 846], "black"),
            o(7, "pen", "笔", [433, 641, 526, 839], "gray"),
            o(8, "block", "积木", [659, 560, 739, 745], "orange", "方块", "cube"),
        ],
    )
    P[24] = photo(
        24, [o(3, "microwave", "微波炉", [115, 0, 809, 695], open_state="open")]
    )
    P["Z024"] = photo(
        "Z024",
        [
            o(
                4,
                "cabinet",
                "柜子",
                [0, 0, 996, 725],
                None,
                "柜门",
                "cupboard",
                open_state="open",
            ),
            o(5, "plate", "盘子", [298, 155, 475, 291], "white"),
        ],
    )
    P["Z026"] = photo(
        "Z026",
        [
            o(
                6,
                "cabinet",
                "柜子",
                [236, 4, 954, 485],
                None,
                "柜门",
                "cupboard",
                open_state="closed",
            ),
            o(8, "drawer", "抽屉", [0, 20, 331, 490], open_state="closed"),
        ],
    )
    P["Z081"] = photo(
        "Z081",
        [
            table([7, 106, 999, 818]),
            o(
                3,
                "basket",
                "收纳筐",
                [41, 278, 451, 622],
                "white",
                "篮子",
                "白筐",
                "basket",
                "筐",
                "篮筐",
            ),
            o(9, "plate", "盘子", [463, 473, 665, 677], "white", "餐盘"),
            o(13, "plate", "盘子", [688, 501, 905, 719], "white", "餐盘"),
            o(4, "cup", "杯子", [841, 301, 955, 487], "yellow", "水杯"),
            o(10, "fork", "叉子", [883, 511, 935, 715], None, "餐叉"),
        ],
    )
    P["Z088"] = photo(
        "Z088",
        [
            table([0, 209, 1000, 603]),
            o(6, "bottle", "调料瓶", [142, 172, 248, 484], "brown", "瓶子"),
            o(9, "bottle", "调料瓶", [301, 159, 380, 459], "brown", "瓶子"),
            o(3, "tray", "托盘", [386, 299, 728, 508], "black"),
        ],
    )
    P["R000_036"] = photo(
        "R000_036",
        [
            table([43, 122, 817, 695]),
            apple([216, 173, 300, 289], 6),
            o(11, "bowl", "碗", [293, 225, 440, 349], "white", "小碗"),
            o(3, "can", "饮料罐", [416, 204, 501, 387], "gold", "罐子", "易拉罐"),
        ],
    )
    P["R052_025"] = photo(
        "R052_025",
        [
            table([192, 97, 844, 468]),
            apple([457, 246, 566, 369], 6),
            o(2, "drawer", "抽屉", [252, 649, 784, 1000], open_state="open"),
            o(14, "plate", "盘子", [595, 239, 768, 368]),
            o(8, "can", "罐子", [302, 180, 408, 370]),
        ],
    )
    P["R000_047"] = photo(
        "R000_047",
        [
            table([50, 52, 675, 500]),
            o(9, "bottle", "瓶子", [552, 82, 647, 358], None, "水瓶"),
            o(4, "bowl", "碗", [385, 207, 508, 337], "white"),
            o(8, "drawer", "抽屉", [211, 717, 653, 1000], open_state="open"),
        ],
    )
    P["B000_037"] = photo(
        "B000_037",
        [
            table([0, 74, 1000, 1000]),
            o(8, "banana", "香蕉", [467, 201, 583, 389], "yellow"),
            o(2, "drawer", "抽屉", [259, 187, 573, 633], open_state="open"),
        ],
    )
    P["B021_030"] = photo(
        "B021_030",
        [
            table([0, 0, 996, 983]),
            o(6, "banana", "香蕉", [235, 210, 347, 349], "yellow"),
            o(9, "broccoli", "西兰花", [356, 270, 475, 424], "green"),
            o(7, "drawer", "抽屉", [476, 269, 954, 920], open_state="closed"),
        ],
    )
    P["B004_004"] = photo(
        "B004_004",
        [
            table([0, 261, 831, 899]),
            o(5, "banana", "香蕉", [601, 430, 703, 625], "yellow"),
            o(
                7,
                "cutting_board",
                "砧板",
                [351, 362, 559, 696],
                "green",
                "菜板",
                "cutting board",
            ),
            o(4, "bowl", "碗", [45, 370, 313, 642], "orange"),
        ],
    )
    P["B083_017"] = photo(
        "B083_017",
        [
            table([0, 49, 1000, 1000]),
            o(4, "fork", "叉子", [317, 362, 532, 676], "red", "餐叉"),
            o(9, "cup", "杯子", [499, 74, 699, 308], "orange", "水杯"),
            o(5, "banana", "香蕉", [482, 594, 718, 933], "yellow"),
            o(7, "toy", "玩具", [795, 270, 899, 487]),
        ],
    )
    P["B083_029"] = photo(
        "B083_029",
        [
            table([0, 38, 1000, 1000]),
            o(3, "block", "积木", [174, 373, 314, 554], "green", "方块"),
            o(6, "block", "积木", [675, 505, 810, 723], "red", "方块"),
            o(8, "block", "积木", [195, 450, 330, 599], "yellow", "方块"),
        ],
    )
    P["B032_049"] = photo(
        "B032_049",
        [
            o(
                7,
                "rack",
                "收纳盒",
                [0, 227, 392, 768],
                "gray",
                "收纳框",
                "organizer",
                support="compartments",
            ),
            o(
                3,
                "bottle",
                "调料瓶",
                [448, 65, 550, 345],
                "red",
                "瓶子",
                "spice bottle",
            ),
        ],
    )
    P["R007_055"] = photo(
        "R007_055",
        [
            o(
                4,
                "shelf",
                "货架",
                [155, 0, 798, 553],
                None,
                "饮料架",
                "置物架",
                "架子",
                support="multiple_surfaces",
            ),
            o(
                2,
                "can",
                "饮料罐",
                [399, 175, 480, 335],
                "red",
                "易拉罐",
                "罐子",
                "soda can",
            ),
            o(10, "bottle", "水瓶", [624, 376, 712, 509], None, "瓶子"),
        ],
    )
    P["R052_003"] = photo(
        "R052_003",
        [
            o(
                7,
                "shelf",
                "货架",
                [46, 0, 985, 675],
                None,
                "饮料架",
                "置物架",
                "架子",
                support="multiple_surfaces",
            ),
            o(8, "can", "饮料罐", [552, 294, 647, 452], "gold", "罐子"),
            o(9, "can", "饮料罐", [537, 500, 620, 635], "green", "罐子"),
            o(11, "can", "饮料罐", [626, 495, 700, 639], "blue", "罐子"),
        ],
    )
    # Only for isolated arm selection tests. The image does not prove rig capability.
    for k in [3, "Z088", "Z081", "R000_036", "B083_017"]:
        P[k].update(arms=2, arm_source="simulated_dual_capability")
    for k in ["bottles", "dishes", "bowl", "utensils"]:
        S[k].update(arms=2, arm_source="simulated_dual_capability")


# Named scene roles pair the same referent across independent spaces.
# Source/target resolution is fixed before any benchmark output is read.
PAIRS = {
    "bc": (17, 3, {"b": (10, 8), "c": (15, 6), "t": (1, 1)}),
    "p": ("pens", 1, {"l": (19, 3), "r": (2, 7), "t": (1, 1)}),
    "a": ("bowl", "R000_036", {"a": (12, 6), "b": (3, 11), "c": (15, 3), "t": (1, 1)}),
    "d": (
        "dishes",
        "Z081",
        {
            "c": (8, 4),
            "f": (6, 10),
            "l": (2, 9),
            "r": (5, 13),
            "b": (13, 3),
            "t": (1, 1),
        },
    ),
    "f": (
        "utensils",
        "B083_017",
        {"f": (4, 4), "b": (13, 5), "c": (8, 9), "t": (1, 1)},
    ),
    "b": ("bottles", "Z088", {"l": (3, 6), "r": (16, 9), "t": (1, 1), "p": (9, 3)}),
    "c": ("cutting_board", "B004_004", {"b": (21, 5), "c": (7, 7), "t": (1, 1)}),
    "u": ("drawer", "B000_037", {"b": (8, 8), "d": (2, 2)}),
    "g": (
        "produce",
        "B021_030",
        {"b": (11, 6), "v": (12, 9), "d": (9, 7), "t": (1, 1)},
    ),
    "x": ("blocks", "B083_029", {"r": (10, 6), "g": (12, 3), "t": (1, 1)}),
    "ap": ("plate", "R052_025", {"a": (7, 6), "p": (10, 14)}),
    "ad": (23, "R052_025", {"a": (10, 6), "d": (9, 2)}),
    "s": ("soda", "R007_055", {"c": (8, 2), "b": (7, 10), "s": (2, 4)}),
    "k": ("storage", "B032_049", {"b": (5, 3), "k": (17, 7)}),
}


def formal():
    rows, add = make("E")

    def p(pair, roles, text, ar=None):
        scene, photo, mapping = PAIRS[pair]
        (a, b), (c, d) = [mapping[q] for q in roles]
        add(text, PLACE, scene, (a, c), photo, (b, d), relation, ar=ar)

    relation = "inside"
    p("a", "ab", "把红苹果搁进白碗里")
    p("b", "lp", "左手把左边那瓶调料放进托盘", 1)
    p("d", "cb", "水杯帮我放进白色篮子里")
    p("d", "lb", "把左侧盘子收到筐里")
    p("ad", "ad", "帮我把苹果放进拉开的抽屉")
    p("f", "fc", "用右手把叉子放进杯子里", 2)
    p("u", "bd", "香蕉放进已经拉开的抽屉里就行")
    p("b", "rp", "Put the bottle on the right into the tray.")
    p("a", "cb", "Place the can inside the white bowl.")
    p("d", "fb", "叉子收到白筐里面")
    p("d", "rb", "用右臂把右侧餐盘放进篮子", 2)
    p("b", "lp", "请将左边那瓶放入托盘")
    p("a", "ab", "左臂把苹果放进碗里就好", 1)
    p("d", "cb", "Put the cup into the basket with your right hand.", 2)
    p("b", "rp", "把右边那瓶调料装到托盘里")
    p("a", "cb", "把饮料罐搁在碗里面吧")
    p("d", "lb", "Place the left plate in the basket.")
    p("d", "fb", "用左手将餐叉放入白色收纳筐", 1)
    p("u", "bd", "拿起香蕉放到抽屉里面")
    p("ad", "ad", "请把红苹果放到抽屉里去")
    relation = "on"
    p("c", "bc", "把香蕉搁在绿色砧板上")
    p("d", "fl", "餐叉帮我放在左边那只盘子上")
    p("d", "cr", "水杯放到右手边的餐盘上")
    p("b", "rp", "把右侧调料瓶摆到托盘上")
    p("d", "fr", "Put the fork on the right plate.")
    p("ap", "ap", "把苹果摆到餐盘上面")
    p("d", "rl", "把右边的盘子叠在左边的盘子上")
    p("x", "gr", "用机械臂把绿色积木叠到红色积木上")
    p("d", "cl", "用左手将杯子摆在左边的盘子上", 1)
    p("b", "lp", "Put the left bottle on the tray with your left hand.", 1)
    p("x", "gt", "把最上面的绿色积木拿下来放到桌上")
    p("b", "rp", "右臂把右边那瓶放到托盘上", 2)
    p("d", "cr", "用右手把杯子放到右侧餐盘上", 2)
    p("d", "fr", "用右臂把叉子搁在右边盘子上", 2)
    p("ap", "ap", "请把红苹果搁在盘子上")
    p("d", "lr", "Stack the left plate on the right plate.")
    p("c", "bc", "请将香蕉放到菜板上")
    p("b", "lp", "把左边的瓶子安放在托盘上")
    p("d", "cl", "Place the cup on the left plate.")
    p("d", "fl", "用右手把叉子放到左侧餐盘上面", 2)
    relation = "left"
    p("bc", "cb", "水杯放到水瓶左手边")
    p("a", "ab", "帮我把苹果挪到碗的左边")
    p("x", "rg", "红色积木摆到绿色积木左侧")
    p("g", "vb", "西兰花放香蕉左边吧")
    p("p", "rl", "Put the pen on the right to the left of the other pen.")
    p("b", "rp", "把右边的瓶子放在托盘左边")
    p("f", "fb", "用左手把红色叉子放到香蕉左边", 1)
    p("c", "bc", "香蕉放在砧板左手边")
    p("d", "fr", "把叉子摆到右边盘子的左侧")
    p("f", "bc", "Put the banana to the left of the orange cup.")
    p("a", "cb", "右手把饮料罐摆在碗左边", 2)
    p("bc", "bc", "麻烦左臂把水瓶放到杯子左侧", 1)
    relation = "right"
    p("a", "ac", "把苹果摆到罐子右边")
    p("x", "gr", "绿色方块放在红色方块右侧")
    p("c", "bc", "Place the banana to the right of the cutting board.")
    p("p", "lr", "请把左边那支笔放到另一支的右侧")
    p("bc", "cb", "右臂将水杯放到瓶子右方", 2)
    p("b", "lp", "把左侧瓶子摆在托盘右边")
    p("d", "fl", "叉子放左边盘子的右边")
    p("g", "bv", "Put the banana on the right side of the broccoli.")
    p("f", "bf", "把香蕉放到红叉子的右手边")
    p("a", "ba", "请用左手将碗放到苹果右侧", 1)
    p("bc", "bc", "把水瓶放在杯子的右边吧")
    p("f", "fc", "Put the fork to the right of the cup using your right arm.", 2)
    relation = "front"
    p("d", "cb", "麻烦把杯子放在篮子前面")
    p("c", "bc", "帮我把香蕉放砧板前边")
    p("a", "ca", "易拉罐就摆在苹果前方")
    p("b", "rp", "Put the right bottle in front of the tray.")
    p("f", "bf", "用右手把香蕉放在叉子前面", 2)
    p("d", "fr", "右边那个盘子前面放上叉子")
    p("g", "vb", "把西兰花摆在香蕉前边")
    p("bc", "bc", "用左臂把瓶子移到杯子前面", 1)
    p("p", "rl", "右边的笔放左边那支笔前方")
    p("x", "rg", "Place the red block in front of the green one.")
    p("f", "cb", "杯子帮我放到香蕉正前方")
    p("a", "ab", "把苹果往白碗前面放一下")
    relation = "behind"
    p("bc", "cb", "杯子请放瓶子后面")
    p("d", "lb", "把左边的盘子放到白筐后方")
    p("a", "bc", "用右臂把碗放到饮料罐后边", 2)
    p("f", "fb", "Set the red fork behind the banana.")
    p("b", "lp", "左手把左侧调料瓶摆到托盘后面去", 1)
    p("g", "bv", "请把香蕉放到西兰花后头")
    p("p", "lr", "把左侧的笔移到右边的笔后面")
    p("d", "cl", "Place the cup behind the plate on the left.")
    p("c", "bc", "把香蕉放在绿色砧板后侧")
    p("x", "gr", "把绿色的积木摆在红色的后面")
    p("a", "ac", "苹果放到饮料罐后边就好")
    p("bc", "bc", "Use your right hand to put the bottle behind the mug.", 2)
    relation = "near"
    p("a", "ab", "把苹果放到白碗旁边")
    p("f", "bc", "把香蕉放到水杯旁边")
    p("d", "fb", "餐叉放篮子边上就行")
    p("bc", "cb", "Set the cup next to the bottle.")
    p("c", "bc", "香蕉帮我搁在砧板旁")
    p("g", "vb", "请把西兰花放到香蕉附近")
    p("b", "rp", "把右边那瓶调料摆在托盘旁边")
    p("x", "rg", "红色积木放绿色积木旁边")
    p("p", "rl", "把右边那支笔放到另一支笔旁边")
    p("d", "cl", "Put the cup beside the left plate.")
    p("a", "cb", "用右手把易拉罐放到碗旁边", 2)
    p("bc", "bc", "我想让左臂把水瓶放在杯子边上", 1)
    assert len(rows) == 100

    def pos(cat, pair, roles, relation, text, r1, r2, layer=None):
        scene, photo, mapping = PAIRS[pair]
        (a, b), (c, d) = [mapping[q] for q in roles]
        add(
            text,
            PLACE,
            scene,
            (a, c),
            photo,
            (b, d),
            relation,
            cat=cat,
            region=(r1, r2),
            layer=layer,
        )

    s = "shelf"
    pos(
        s,
        "s",
        "cs",
        "on",
        "把红罐饮料放到货架最下面那层左边",
        [195, 684, 430, 832],
        [300, 352, 467, 495],
        1,
    )
    pos(
        s,
        "s",
        "cs",
        "on",
        "把红色易拉罐放到架子底层的中间",
        [378, 678, 615, 834],
        [424, 364, 568, 495],
        1,
    )
    pos(
        s,
        "s",
        "bs",
        "on",
        "把水瓶挪到货架从下数第二层的右侧",
        [534, 450, 801, 605],
        [503, 175, 675, 322],
        2,
    )
    pos(
        s,
        "s",
        "bs",
        "on",
        "把水瓶摆在架子上，从底下数第二层找个空位",
        [184, 454, 799, 604],
        [277, 174, 687, 321],
        2,
    )
    pos(
        s,
        "s",
        "cs",
        "on",
        "Put the red soda can on the bottom shelf in a vacant spot.",
        [178, 673, 664, 837],
        [289, 359, 614, 495],
        1,
    )
    c = "compartment"
    pos(
        c,
        "k",
        "bk",
        "inside",
        "把红瓶放进收纳盒前排最左的格子",
        [119, 444, 242, 619],
        [0, 374, 115, 556],
    )
    pos(
        c,
        "k",
        "bk",
        "inside",
        "帮我把红色调料瓶放进分格收纳筐的右后格",
        [383, 242, 516, 404],
        [221, 306, 365, 456],
    )
    pos(
        c,
        "k",
        "bk",
        "inside",
        "把调料瓶放到灰色收纳盒后排中间格里",
        [275, 248, 375, 402],
        [128, 271, 252, 411],
    )
    pos(
        c,
        "k",
        "bk",
        "inside",
        "把红瓶放入收纳框前排靠右那个格子",
        [409, 441, 524, 616],
        [109, 388, 266, 552],
    )
    pos(
        c,
        "k",
        "bk",
        "inside",
        "Put the red bottle into a free compartment in the organizer.",
        [87, 231, 532, 652],
        [0, 240, 366, 592],
    )
    e = "edge"
    pos(
        e,
        "b",
        "lp",
        "on",
        "左边那瓶调料放到托盘左下角",
        [478, 488, 602, 603],
        [397, 403, 512, 491],
    )
    pos(
        e,
        "b",
        "rp",
        "on",
        "右侧瓶子放在托盘右后角的空位",
        [676, 346, 800, 445],
        [556, 305, 683, 396],
    )
    pos(
        e,
        "x",
        "rt",
        "on",
        "把红色积木摆到桌子右下角",
        [721, 670, 928, 860],
        [606, 686, 952, 957],
    )
    pos(
        e,
        "d",
        "fb",
        "inside",
        "请把餐叉放在白色收纳筐里靠后沿的位置",
        [122, 348, 369, 451],
        [103, 358, 405, 480],
    )
    pos(
        e,
        "b",
        "lp",
        "on",
        "Set the left bottle down near the front edge of the tray.",
        [486, 521, 824, 620],
        [405, 405, 682, 484],
    )
    z = "region"
    pos(
        z,
        "d",
        "cb",
        "inside",
        "把杯子放进白筐，挑个靠中间的空位",
        [176, 377, 318, 498],
        [149, 394, 333, 523],
    )
    pos(
        z,
        "f",
        "ft",
        "on",
        "把餐叉摆到桌面左半边的空处",
        [109, 243, 447, 803],
        [41, 118, 424, 769],
    )
    pos(
        z,
        "b",
        "rp",
        "on",
        "右边那瓶请摆在托盘中央",
        [554, 407, 735, 573],
        [464, 333, 619, 464],
    )
    pos(
        z,
        "x",
        "rt",
        "on",
        "把红色积木移到桌面正中央",
        [390, 426, 632, 645],
        [366, 430, 621, 649],
    )
    pos(
        z,
        "c",
        "bc",
        "on",
        "Place the banana on an empty spot in the middle of the cutting board.",
        [323, 347, 510, 543],
        [392, 420, 548, 598],
    )
    add("用左手拿起水瓶就行", SOURCE, 17, 10, 3, 8, ar=1)
    add("帮忙抓一下右边的瓶子", SOURCE, "bottles", 16, "Z088", 9)
    add("请用右手抓起杯子", SOURCE, 17, 15, 3, 6, ar=2)
    add("把左边的笔夹起来", SOURCE, "pens", 19, 1, 3)
    add("能帮忙把西兰花拿起来吗", SOURCE, "produce", 12, "B021_030", 9)
    add("抓起最上面那块绿色积木", SOURCE, "blocks", 12, "B083_029", 3)
    add("我想让左臂拿起右边的盘子", SOURCE, "dishes", 5, "Z081", 13, ar=1)
    add("Lift the red block off the table.", SOURCE, "blocks", 10, "B083_029", 6)
    add("Grab the pen on the right.", SOURCE, "pens", 2, 1, 7)
    add("帮我把那根黄色香蕉拿起来", SOURCE, "utensils", 13, "B083_017", 5)
    add("开一下柜子门", "Open", 10, 9, "Z026", 6)
    add("麻烦打开微波炉的门", "Open", 24, 8, 25, 1)
    add("抽屉给我拉出来", "Open", 24, 9, 21, 1)
    add("拉开上面第一层抽屉", "Open", 24, 9, "Z026", 8, layer=1)
    add("把从上往下数第二个抽屉打开", "Open", 24, 9, "Z026", 8, layer=2)
    add("Please open the cabinet door.", "Open", 10, 9, "Z026", 6)
    add(
        "Can you pull out the second drawer from the top?",
        "Open",
        24,
        9,
        "Z026",
        8,
        layer=2,
    )
    add("帮忙把抽屉拉出来一点", "Open", 24, 9, 21, 1)
    add("帮我开一下微波炉", "Open", 24, 8, 25, 1)
    add("麻烦把柜门拉开", "Open", 10, 9, "Z026", 6)
    add("把拉开的抽屉推回去", "Close", 23, 9, 20, 1)
    add("麻烦你关好柜门", "Close", 12, 9, "Z024", 4)
    add("抽屉帮我合上吧", "Close", 23, 9, 20, 1)
    add("把开着的柜子关上", "Close", 12, 9, "Z024", 4)
    add("Push the open drawer back in.", "Close", 23, 9, 20, 1)
    add("Shut the cabinet doors, please.", "Close", 12, 9, "Z024", 4)
    add("请你把抽屉关严", "Close", 23, 9, 20, 1)
    add("把柜子的门带上", "Close", 12, 9, "Z024", 4)
    add("帮我把露在外面的那个抽屉推进去", "Close", 23, 9, 20, 1)
    add("把柜门合拢吧", "Close", 12, 9, "Z024", 4)
    return rows


def guardrails():
    rows, add = make("N")

    def group(cat, scene, real, lines):
        for item in lines:
            add(item, "standard", scene, 0, real, 0, cat=cat)

    group(
        "edit",
        17,
        3,
        [
            "给水瓶换个蓝色",
            "在杯子左边新增一个瓶子",
            "删掉杯子",
            "把瓶子缩小一点",
            "Make the cup bright green.",
        ],
    )
    group(
        "query",
        "bottles",
        "Z088",
        [
            "右边的瓶子叫什么",
            "左边的瓶子在哪儿",
            "帮我数数有几瓶调料",
            "托盘里有没有瓶子",
            "Is the left bottle inside the tray?",
        ],
    )
    group(
        "multi",
        "dishes",
        "Z081",
        [
            "把两个盘子都放入篮子",
            "先把杯子放进筐里再拿叉子",
            "把右盘子和杯子摆到左盘子旁边",
            "帮忙整理一下桌上所有餐具",
            "Stack the plates and then pick up the cup.",
        ],
    )
    group(
        "negated",
        "bowl",
        "R000_036",
        [
            "先别拿苹果",
            "不要把苹果放进碗",
            "算了，取消刚才那步",
            "先别动那个罐子",
            "Do not touch the apple.",
        ],
    )
    group(
        "context",
        "pens",
        1,
        [
            "另一个就行",
            "换成左边那支",
            "把它放回原处",
            "接着做刚才的事",
            "No, the other one.",
        ],
    )
    group(
        "precondition",
        24,
        "B021_030",
        [
            "把桌上的东西全放进关着的抽屉",
            "请把东西放进没拉开的抽屉里",
            "拉开抽屉再把物品放进去",
            "打开抽屉再关上",
            "Open the drawer, then shut it.",
        ],
    )
    return rows


def check(split, rows, counts):
    assert Counter(r["lang"] for r in rows) == dict(zip(["zh", "en"], counts)), split
    assert len(rows) == len({r["text"] for r in rows})
    for row in rows:
        for key, mode in row["modes"].items():
            assert Path(mode["image"]).is_file()
            assert len(mode["objects"]) == len({x["id"] for x in mode["objects"]})
            if "region" in mode:
                b = mode["region"]
                assert b[0] < b[2] and b[1] < b[3]
                d = next(
                    x["bbox_2d"]
                    for x in mode["objects"]
                    if x["id"] == mode["expected"]["d"]
                )
                assert (
                    b[0] >= d[0] and b[1] >= d[1] and b[2] <= d[2] and b[3] <= d[3]
                ), (row["id"], key, b, d)
    if split == "eval":
        assert Counter(r["category"] for r in rows) == {
            "inside": 20,
            "on": 20,
            "left": 12,
            "right": 12,
            "front": 12,
            "behind": 12,
            "near": 12,
            "shelf": 5,
            "compartment": 5,
            "edge": 5,
            "region": 5,
            "Open": 10,
            "Close": 10,
            "PickUp": 10,
        }


def main():
    folder = Path(sys.argv[1])
    catalog(folder)
    primary = formal()
    negative = guardrails()
    check("eval", primary, (120, 30))
    check("negative", negative, (24, 6))
    lang = lambda txt: re.sub(r"[\W_]+", "", txt.casefold())
    test = {lang(row["text"]) for row in primary + negative}
    development = {
        lang(json.loads(line)["text"])
        for line in (folder / "dev.jsonl").read_text().splitlines()
    }
    assert not test & development
    trained = folder.parent / "classification/train.json"
    if trained.exists():
        old = {lang(t) for t in json.loads(trained.read_text())["samples"]}
        assert not old & test, old & test
    freeze(folder, "eval", primary)
    freeze(folder, "negative", negative)
    frames = {}
    for row in primary + negative:
        for mode, entry in row["modes"].items():
            if mode == "sim_truth":
                continue
            f = Path(entry["image"])
            frames[str(f)] = {
                "mode": mode,
                "sha256": sha256(f.read_bytes()).hexdigest(),
            }
    manifest = {
        "splits": {
            s: sha256((folder / (s + ".jsonl")).read_bytes()).hexdigest()
            for s in ("eval", "dev", "negative")
        },
        "photos": frames,
        "arm_count_note": "Explicit two-arm exercises simulate paired capability irrespective of the photographed robot.",
        "supervision": "Photo references are for external scoring only. Physical evidence, available regions and actual hand state are distinct.",
        "labels": "Visual windows are approximate independent image-plane regions. Grasp clearance, depth, and control are not evaluated.",
    }
    report = folder / "cases_frozen.json"
    if report.exists():
        assert json.loads(report.read_text()) == manifest, "frozen evidence changed"
    else:
        report.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(Counter(t["mode"] for t in frames.values()))


if __name__ == "__main__":
    main()
