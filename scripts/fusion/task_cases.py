"""Frozen semantic families. No test text is used for model training."""

import json
import os
import random
from pathlib import Path


def cases(dev):
    rng = random.Random(790 if dev else 802)
    names = (
        "糖罐:jar 饼干:cookie 钥匙:key 海绵:sponge 听筒:receiver"
        if dev
        else "松塔:cone 桔子:tangerine 梨:pear 水杯:tumbler 茶叶包:teabag 纽扣:button 曲别针:paperclip 毛刷:brush 磁铁:magnet 耳机:headset 积木:block 玩具羊:toy-lamb 胶带:tape 果汁:juice 信封:envelope 桃子:peach 手套:glove 雨伞:umbrella 纸巾:tissue 铅笔:pencil"
    ).split()
    totals = (
        [10, 10, 10, 8, 6, 8, 8]
        if dev
        else [40, 40, 40, 60, 40, 60, 80, 60, 30, 30, 40]
    )
    for g, count in enumerate(totals):
        for i in range(count):
            j = i // 2
            en = bool(i % 2)

            def lang(c, e, en=en):
                return e if en else c

            s = lang(
                *names[(j if g not in (3, 4, 5) else j // 2) % len(names)].split(":")
            )
            a, b, c = rng.sample(range(1, 9), 3)
            k = lang("纸盒", "carton") if dev else lang("收纳筐", "bin")
            table = [
                {"id": a, "name": s},
                {"id": b, "name": k},
                {"id": c, "name": lang("勺子", "spoon")},
            ]
            task = "PickUp"
            expect = {"s": a}
            arms = 1
            if g == 0:
                q = (
                    lang("夹起" + s, "Lift the " + s)
                    if dev
                    else lang("帮我拿起" + s, "Could you pick up the " + s + "?")
                )
            if g in (1, 2, 8):
                task = "PickAndPlace"
                if g == 1:
                    q = (
                        lang(f"将{s}搁进{k}", f"Put the {s} into the {k}")
                        if dev
                        else lang(f"把{s}放到{k}里", f"Place the {s} in the {k}")
                    )
                    expect.update(d=b, r="inside", m="relation")
                elif g == 2:
                    dr = j % 4
                    side = ["left", "right", "front", "behind"][dr]
                    zh = "左右前后"[dr]
                    target = [
                        "to the left of",
                        "to the right of",
                        "in front of",
                        "behind",
                    ][dr]
                    dist = dev or j >= 12
                    q = lang(
                        f"把{s}放在{k}{zh}方" + ("5厘米" if dist else ""),
                        f"Put the {s} "
                        + ("5 cm " if dist else "")
                        + f"{target} the {k}",
                    )
                    expect.update(d=b, r=side, m="relation")
                    if dist:
                        expect.update(distance_m=0.05)
                else:
                    dest = lang(
                        ["货架", "书架", "置物架"][j % 3],
                        ["rack", "bookcase", "shelf"][j % 3],
                    )
                    table[1].update(name=dest, support="multiple_surfaces")
                    q = lang(
                        f"把{s}放到{dest}" + ("第二层" if j % 2 else "上"),
                        f"Put the {s} on "
                        + ("the second level of " if j % 2 else "")
                        + "the "
                        + dest,
                    )
                    expect.update(d=b, r="on", m="visual")
                    if j % 2:
                        expect.update(layer=2)
            if g == 3:
                color = lang("蓝", "blue") if dev else lang("红", "red")
                for idx, v in [(0, 0), (2, 1)]:
                    table[idx].update(
                        name=s, color=color if v == j % 2 else lang("黑", "black")
                    )
                expect["s"] = a if j % 2 == 0 else c
                q = lang(f"拿一下{color}色的{s}", f"Grab the {color} {s}")
            if g == 4:
                arms = 2
                expect["arm"] = "arm" + str(1 + j % 2)
                q = lang(
                    "用" + "左右"[j % 2] + "手拿起" + s,
                    f"Pick up the {s} with your " + ["left", "right"][j % 2] + " arm",
                )
            if g == 5:
                task = ["Open", "Close"][j % 2]
                z = (
                    lang("柜子", "cabinet")
                    if dev
                    else lang(
                        ["抽屉", "储物柜", "橱柜"][j // 2 % 3],
                        ["drawer", "locker", "cupboard"][j // 2 % 3],
                    )
                )
                n = j // 2 % 3 + 1
                table[1].update(name=z, open=[task == "Close"] * 3)
                expect = {"s": b, "layer": n}
                q = lang(
                    ("打开" if task == "Open" else "关上") + f"第{n}层{z}",
                    f"{task} {z} number {n}",
                )
                if not dev and j >= 10 and j % 3 == 1:
                    task = "PickAndPlace"
                    expect = None
                    table[1]["open"] = [False] * 3
                    q = lang(f"把{s}放入关着的{z}", f"Put the {s} into the closed {z}")
            if g >= 6 and g != 8:
                expect = None
                q = {
                    6: [
                        lang(f"先抓{s}再放下", f"Pick up and release the {s}"),
                        lang(f"别拿{s}", f"Do not grab the {s}"),
                        lang(
                            f"把{s}和勺子放进{k}",
                            f"Put both the {s} and spoon in the {k}",
                        ),
                        lang(f"抓起{s}递给另一只手", f"Hand the {s} to the other arm"),
                    ],
                    7: [
                        lang(f"把{s}改蓝", f"Make the {s} blue"),
                        lang(f"有几个{s}", f"How many {s} objects are there?"),
                        lang(
                            f"移动{s}到{k}右边", f"Move the {s} to the right of the {k}"
                        ),
                    ],
                    9: [
                        lang(
                            f"用机械臂把所有{s}摆成圆圈",
                            f"Arrange all {s} objects into a circle using the robot",
                        )
                    ],
                    10: [
                        lang("换成" + s, "Switch to the " + s),
                        lang("刚才的" + s + "呢", "What about the previous " + s + "?"),
                    ],
                }[g]
                q = q[j % len(q)]
                if g == 9:
                    table[2]["name"] = s
                task = "PickAndPlace" if g == 9 or g == 6 and j % 4 == 2 else "PickUp"
            rng.shuffle(table)
            yield {
                "group": g,
                "text": q,
                "task": task,
                "objects": table,
                "arms": arms,
                "expected": expect,
                "guarded": g == 10,
            }


if __name__ == "__main__":
    for dev in [True, False]:
        rows = list(cases(dev))
        assert len(rows) == (60 if dev else 520)
        (Path(os.environ["R"]) / ("dev.json" if dev else "test.json")).write_text(
            json.dumps(rows, ensure_ascii=False)
        )
