"""Pre-annotated boundaries, multi-turn and abstention pairs. No model calls."""

from collections import Counter
from paths46 import ROOT, dump_jsonl
from cases46 import ASSETS, COLORS, DIRECTIONS
from fixtures46 import Fixtures

PAIRS = [(1, 14), (2, 15), (3, 19), (7, 34), (15, 10), (21, 2), (38, 1), (42, 3), (56, 14), (10, 30)]


def boundary(fx):
    for group in range(8):
        for i, (k, l) in enumerate(PAIRS):
            en = i in ((3 + group) % 10, (7 + group) % 10)
            title, obj = ASSETS[k]
            other, ref = ASSETS[l]
            zh, eng, rel = DIRECTIONS[(i + group) % 4]
            room = fx.make((k, "left_half", None), (l, "right_half", None))
            color, paint = COLORS[(i + group) % 6]
            prefix = ("请", "麻烦你", "帮我", "请帮忙", "")[i % 5]
            if group == 0:
                category = "move"
                want = dict(
                    domain="scene_edit",
                    fast=False,
                    operation="move_relative",
                    object_id=8,
                    reference=9,
                    relation=rel,
                )
                txt = (
                    f"Would you move the {obj} {eng} the {ref}?",
                    prefix + f"把{title}移到{other}的{zh}去",
                )[not en]
            elif group == 1:
                category = "shift"
                want = dict(
                    domain="scene_edit",
                    fast=False,
                    operation="move_relative",
                    object_id=8,
                    reference=9,
                    relation=rel,
                )
                txt = (
                    f"Shift the {obj} {eng} the {ref}, please.",
                    prefix + f"将桌上的{title}挪到{other}{zh}",
                )[not en]
            elif group == 2:
                category = "robot_move"
                want = dict(
                    domain="robot_task",
                    fast=True,
                    operation="PickAndPlace",
                    object_id=8,
                    reference=9,
                    relation=rel,
                )
                txt = (
                    f"Have the robot move the {obj} {eng} the {ref}.",
                    prefix + f"让机械臂把{title}移到{other}的{zh}",
                )[not en]
            elif group == 3:
                category = "ordinary_place"
                want = dict(
                    domain="robot_task",
                    fast=True,
                    operation="PickAndPlace",
                    object_id=8,
                    reference=9,
                    relation=rel,
                )
                txt = (
                    f"Please set the {obj} down {eng} the {ref}.",
                    prefix + f"将{title}放到{other}的{zh}吧",
                )[not en]
            elif group == 4:
                category = "container"
                room = fx.make((k, "left_half", None), (12, "right_half", None))
                want = dict(
                    domain="robot_task",
                    fast=True,
                    operation="PickAndPlace",
                    object_id=8,
                    reference=9,
                    relation="inside",
                )
                txt = (
                    f"Could you put the {obj} inside the basket?",
                    prefix + f"把桌上的{title}放进篮子里吧",
                )[not en]
            elif group == 5:
                category = "add_near"
                room = fx.make((l, "center", None))
                want = dict(
                    domain="scene_edit",
                    fast=True,
                    operation="add",
                    asset=k,
                    color=None,
                    reference=8,
                    relation="near",
                    region=None,
                )
                txt = (
                    f"Beside the {ref}, please add a single {obj}.",
                    prefix + f"在{other}旁边新增一个{title}吧",
                )[not en]
            else:
                category = "scene_layout" if group == 6 else "robot_layout"
                room = fx.make((k, "left_half", None), (k, "right_half", None), (k, "center", None))
                want = dict(
                    domain="scene_layout" if group == 6 else "robot_task", fast=False, operation="layout"
                )
                pattern, pattern_en = [("一排", "a row"), ("三角形", "a triangle"), ("一列", "a column")][
                    i % 3
                ]
                actor = "用机器人" if group == 7 else ""
                agent = "Using the robot, " if group == 7 else ""
                txt = (
                    agent + f"arrange the three {obj}s in {pattern_en}.",
                    prefix + actor + f"把现有的三个{title}摆成{pattern}",
                )[not en]
            yield dict(
                id=f"X{group * 10 + i + 1:03}",
                scene=room,
                text=txt,
                lang="en" if en else "zh",
                group=category,
                want=want,
            )


def reject(fx):
    for i, (k, l) in enumerate(PAIRS[:5]):
        n, x = ASSETS[k]
        m, y = ASSETS[l]
        room = fx.make((k, "left_half", "red"), (l, "right_half", "blue"))
        amb = fx.make((k, "left_half", "red"), (k, "right_half", "blue"))
        items = [
            ("neg_delete", f"千万不要把{n}删除", f"Whatever you do, do not delete the {x}."),
            ("ask_delete", f"桌上的{n}已经删除了吗？", f"Has the {x} been removed from the table?"),
            ("neg_color", f"别把{n}换成黄色", f"Do not turn the {x} yellow."),
            ("neg_add", f"不要在{m}左侧添加新的{n}", f"Please don't create a {x} to the left of the {y}."),
            ("plural_add", f"在桌面右侧加三个{n}", f"Add three {x}s on the right-hand side."),
            ("mixed_add", f"先增加一个{n}然后把它涂成紫色", f"Create a {x} first, then repaint it purple."),
            ("two_targets", f"帮忙把{n}和{m}一起删除", f"Please erase both the {x} and the {y}."),
            ("collection", f"把桌上所有的{n}改成黑色", f"Make every {x} on the table black."),
            ("mixed_domain", f"把{n}变成白色再拿起{m}", f"Paint the {x} white, then lift the {y}."),
            ("ask_color", f"帮我看看{n}现在是什么颜色", f"Can you tell me what color the {x} is now?"),
            ("ambiguous_remove", f"桌子上的{n}删掉吧", f"Delete the {x} on the table, please."),
            (
                "correction",
                f"算了，还是把刚才那个{n}改回去吧",
                f"Actually, undo the last change to that {x}.",
            ),
        ]
        for g, (key, zh, en) in enumerate(items):
            english = i == (g + 3) % 5
            yield dict(
                id=f"N{g * 5 + i + 1:03}",
                scene=amb if key in ("ambiguous_remove", "collection") else room,
                group=key,
                lang="en" if english else "zh",
                text=en if english else zh,
                want=dict(fast=False, unchanged=g in [0, 1, 2, 3, 9, 10, 11]),
            )


def memory(fx):
    for i, k in enumerate([1, 2, 38, 42, 55]):
        n, x = ASSETS[k]
        u, v = "绿色", "green"
        empty = "empty"
        one = fx.make((k, "center", "orange"))
        amb = fx.make((k, "left_half", "red"), (k, "right_half", "blue"))
        for g, kind in enumerate(
            ["focus", "restart", "revise", "clarify", "cancel", "fresh", "missing", "append"]
        ):
            en = i == (g + 1) % 5
            scene = empty if g in (0, 1, 7) else one if g in (2, 6) else amb

            def expr(a, b):
                return b if en else a

            create = expr(f"请在桌上增加一个{n}吧", f"Please add a {x} on the table.")
            change = expr(f"把它改成{u}", f"Make it {v}.")
            query = expr(f"把{n}改成{u}", f"Turn the {x} {v}.")
            if g == 0:
                steps = [create, change]
                final = {"8": (k, "#00FF00")}
            if g == 1:
                steps = [create, expr("把它删掉", "Delete it.")]
                final = {}
            if g == 2:
                steps = [
                    expr(f"请把{n}改成蓝色", f"Please paint the {x} blue."),
                    expr("改成黄色吧", "Make it yellow instead."),
                ]
                final = {"8": (k, "#FFFF00")}
            if g == 3:
                steps = [query, expr("右侧那一个", "The one on the right.")]
                final = {"8": (k, "#FF0000"), "9": (k, "#00FF00")}
            if g == 4:
                steps = [query, expr("取消刚才的任务", "Cancel that task.")]
                final = {"8": (k, "#FF0000"), "9": (k, "#0000FF")}
            if g == 5:
                steps = [query, expr(f"把蓝色{n}删掉吧", f"Delete the blue {x}.")]
                final = {"8": (k, "#FF0000")}
            if g == 6:
                steps = [expr("把桌面上的网球拍删除", "Delete the tennis racket on the table."), query]
                final = {"8": (k, "#00FF00")}
            if g == 7:
                steps = [create, expr("在它的右边添加一个棒球", "Add a baseball to its right.")]
                final = {"8": (k, None), "9": (3, None)}
            yield dict(
                id=f"M{g * 5 + i + 1:03}",
                scene=scene,
                group=kind,
                lang="en" if en else "zh",
                steps=steps,
                text=steps[-1],
                restart=g == 1,
                new_task=g == 5,
                want=dict(
                    final=final, keep_first=g in [3, 4, 5, 6], follow_up=g not in [5, 6], right_of=g == 7
                ),
            )


def build():
    fx = Fixtures()
    try:
        for name, fn, count in [
            ("boundaries", boundary, 80),
            ("negative", reject, 60),
            ("memory", memory, 40),
        ]:
            rows = sorted(fn(fx), key=lambda r: r["id"])
            assert len(rows) == count and len({r["id"] for r in rows}) == count
            assert Counter(r["lang"] for r in rows)["en"] == count // 5
            dump_jsonl(ROOT / "inputs" / (name + ".jsonl"), rows)
            print(name, len(rows))
    finally:
        fx.close()


if __name__ == "__main__":
    build()
