"""Holdouts with independent scope and geometry oracles. No case IDs go to the planner."""

from fixtures46 import Fixtures
from lock_r3 import R3, checked
from paths46 import ROOT, HISTORY, lines, read, freeze, digest, dump_jsonl
from speech_r3 import seal, move
from robot_agent_brain.scene.colors import ColorResolver


def caution(fx):
    trials = []
    solo = fx.make((181, "center", None))
    known = fx.make((92, "left_half", "red"))
    both = fx.make((108, "right_half", "yellow"), (108, "left_half", "blue"))
    plain = fx.make((3, "left_half", None), (181, "center", None))
    for g, scene, items in [
        (
            "unverified_color",
            solo,
            [
                "桌面上粉色的山竹帮我删掉吧。",
                "把蓝色山竹涂成白色，麻烦了。",
                "给我删了那颗棕色山竹。",
                "把桌子上黑色的山竹移到桌子前边。",
                "Please delete the purple mangosteen on the table.",
            ],
        ),
        (
            "conflicting_color",
            known,
            [
                "去掉桌上最右边的绿色黄瓜。",
                "蓝色的黄瓜，改成黑色就好。",
                "把黄色黄瓜挪到桌子右边去，劳驾。",
                "在黑色的黄瓜前面增加一个梨。",
                "Just remove the pink cucumber for me.",
            ],
        ),
        (
            "no_exclusion",
            plain,
            [
                "麻烦删掉另一颗山竹。",
                "把棒球旁边的另一个山竹挪到桌面右后角。",
                "把另外一个山竹改为金色吧。",
                "桌上的另一个棒球请删了。",
                "Color the other mangosteen pink for me.",
            ],
        ),
        (
            "insufficient_axes",
            "table",
            [
                "加一根胡萝卜，在世界坐标 x=4cm 处。",
                "我想在相机坐标 X=12厘米 Y=8厘米 加个芒果。",
                "在世界坐标 X=3 Y=11cm 处加一个牛油果。",
                "新建个茶杯，世界坐标 X=3厘米，Y=5厘米，Z=1米。",
                "Add a cucumber at world X=5 cm, X=6 cm on the worktop.",
            ],
        ),
        (
            "infeasible_point",
            solo,
            [
                "在世界坐标 X=0厘米 y=0厘米 处加一个胡萝卜",
                "将山竹挪到世界坐标 X=-5米，Y=0米 的地方。",
                "请在世界坐标 (0,0) 厘米处加一只茶杯。",
                "在世界坐标 X=36米，Y=2厘米处新建个蓝色的梨。",
                "Could you add a tea cup at world X=0.0 cm, Y=0 cm?",
            ],
        ),
        (
            "veto",
            both,
            [
                "先别把蓝色胡萝卜挪到桌面左后方。",
                "不要删除那根黄色胡萝卜，谢谢。",
                "蓝色的胡萝卜是不是已经被移到桌子右边了？",
                "我没说要把左边的胡萝卜改成紫色。",
                "Don't move the yellow carrot to the front of the table.",
            ],
        ),
    ]:
        for text in items:
            trials.append(
                dict(
                    id=f"Z{len(trials) + 1:03}",
                    group=g,
                    scene=scene,
                    text=text,
                    lang="en" if text.isascii() else "zh",
                    want=dict(no_write=True, no_robot=True),
                )
            )
    return trials


def transitions(fx):
    result = []
    for n, (a, c, k, target, region, follow, shade, restart) in enumerate(
        [
            (
                179,
                None,
                "把芒果挪到桌子左边去吧",
                8,
                "left_half",
                "刚挪的那个改成绿色",
                "green",
                False,
            ),
            (
                92,
                None,
                "请把黄瓜移到桌面右半区，谢谢啦。",
                8,
                "right_half",
                "把它改紫色吧",
                "purple",
                True,
            ),
            (
                108,
                None,
                "帮我把胡萝卜移到桌子的右后角。",
                8,
                "right_back",
                "改成黄色就好",
                "yellow",
                False,
            ),
            (
                146,
                None,
                "先把茶杯移到桌子左前方去。",
                8,
                "left_front",
                "它换成蓝色。",
                "blue",
                True,
            ),
            (
                178,
                None,
                "Slide the avocado to the left half of the table.",
                8,
                "left_half",
                "Please turn it pink.",
                "pink",
                True,
            ),
            (
                179,
                "blue",
                "把左边的红芒果挪到桌子正中间。",
                8,
                "center",
                "另一个帮忙改成棕色",
                "brown",
                True,
            ),
            (
                108,
                "green",
                "把右边的胡萝卜移到桌面后方，劳烦。",
                9,
                "back_half",
                "把另一根胡萝卜改成橙色",
                "orange",
                False,
            ),
            (
                181,
                "yellow",
                "把红色的山竹移到桌面中央就好。",
                8,
                "center",
                "请把另外一个改成黑色",
                "black",
                True,
            ),
            (
                183,
                "blue",
                "麻烦把蓝色的烧杯挪到桌子的左后角",
                9,
                "left_back",
                "把另一个烧杯涂成绿色",
                "green",
                False,
            ),
            (
                92,
                "purple",
                "Move the rightmost cucumber to the middle of the workbench.",
                9,
                "center",
                "Make the other cucumber yellow, please.",
                "yellow",
                True,
            ),
        ],
        1,
    ):
        scene = (
            fx.make((a, "center", None))
            if not c
            else fx.make((a, "left_half", "red"), (a, "right_half", c))
        )
        result.append(
            dict(
                id=f"U{n:03}",
                text=follow,
                steps=[k, follow],
                restart=restart,
                group="other" if c else "it",
                lang="zh" if not k.isascii() else "en",
                scene=scene,
                want=dict(
                    first=move(target, region=region),
                    second=dict(
                        domain="scene_edit",
                        operation="update_properties",
                        object_id=17 - target if c else target,
                        color=ColorResolver.resolve(shade),
                    ),
                ),
            )
        )
    return result


def archival():
    # Item ids supplied by the archived scene, against the original turn
    # BEFORE image. The earlier policy counted movements only as boundary probes.
    requests = {
        2: move(region="right_front"),
        4: move(region="left_back"),
        6: move(region="center"),
        8: move(region="front_half"),
        11: move(reference=9, relation="right_of"),
        14: move(reference=10, relation="behind"),
        17: move(11, reference=8, relation="near"),
        20: move(12, reference=8, relation="front_of"),
        22: move(region="center"),
        26: move(13, reference=8, relation="right_of", center_cm=20),
        29: move(85, reference=8, relation="left_of", edge_mm=50),
        102: move(delta=[0.05, 0]),
        104: move(delta=[-0.008, 0]),
        108: move(reference=9, relation="front_of"),
        179: move(region="back_half"),
        243: move(7, delta=[0.02, 0]),
        251: move(9, reference=12, relation="near"),
        269: move(7, delta=[-0.01, 0]),
        339: move(10, delta=[0.01, 0]),
    }
    cases = []
    for h in lines(ROOT / "inputs/history.jsonl"):
        k = int(h["id"][1:])
        if k not in requests:
            continue
        path = HISTORY / h["source"] / "before_scene.json"
        assert digest(path.read_bytes()) == h["files"][path.name]
        ref = "archive-" + h["id"]
        freeze(ROOT / f"inputs/scenes/{ref}.json", read(path))
        cases.append(
            dict(
                id=h["id"],
                group="archive_move",
                scene=ref,
                lang="zh",
                text=h["text"],
                want=requests[k],
            )
        )
    assert len(cases) == len(requests)
    dest = ROOT / "inputs/contrast.jsonl"
    dump_jsonl(dest, cases)
    freeze(
        R3 / "datasets/contrast.json",
        dict(
            file=digest(dest.read_bytes()),
            lock=checked(),
            scenes={
                row["scene"]: digest(
                    (ROOT / f"inputs/scenes/{row['scene']}.json").read_bytes()
                )
                for row in cases
            },
        ),
    )
    print("contrast", len(cases))


if __name__ == "__main__":
    checked()
    maker = Fixtures()
    try:
        seal("cautions", caution(maker))
        seal("transitions", transitions(maker))
        archival()
    finally:
        maker.close()
