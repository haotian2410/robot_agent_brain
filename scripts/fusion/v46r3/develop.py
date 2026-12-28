"""Development-only smoke checks using deliberately separate expressions."""

from fixtures46 import Fixtures
from paths46 import ROOT, lines, read, save
from fastedit_r3 import FastEdit, Abstain
from robot_agent_brain.web.protocol import validate_web_scene
from runtime46 import reason


def examples(fx):
    for row in lines(ROOT / "development/development.jsonl")[:30]:
        yield row["want"]["operation"], row["scene"], row["text"]
    s = fx.make((55, "left_half", "purple"), (42, "right_half", "yellow"))
    t = fx.make((55, "left_half", "purple"), (55, "right_half", "blue"))
    anchor = fx.make((42, "center", None))
    multi = fx.make((55, "left_half", "red"), (55, "right_half", "blue"), (42, "right_front", None))
    for line in [
        "把茄子移到桌子右下角",
        "劳烦您把茄子挪到桌子中央吧",
        "把左边的茄子移到桌子前边",
        "把右边那个茄子移到桌子左半边",
        "把紫色茄子挪到柠檬左边",
        "将茄子移至柠檬的正后方",
        "给我把茄子往右挪六厘米",
        "把茄子向前移动80毫米",
        "把茄子平移到世界坐标 X=15cm,Y=-10cm",
        "Move the eggplant to the back of the table.",
        "Shift the purple eggplant to the right of the lemon.",
        "Move the leftmost eggplant to the front half of the table.",
        "Please shift the eggplant right by 4 cm.",
        "把茄子挪到柠檬左边，中心间距20厘米",
        "请将茄子移动至桌面世界坐标 (15,-15) 厘米",
        "想把茄子挪到柠檬旁边，辛苦了！",
        "麻烦把茄子移到桌子前面去，谢谢",
    ]:
        yield "move", t if "边的茄子" in line or "那个" in line or "leftmost" in line else s, line
    for line in [
        "请您在黄色柠檬左边添加一个蓝色的茄子",
        "贴着柠檬加个茄子",
        "在柠檬左边加一根茄子，中心距离二十厘米",
        "在柠檬右方放置一个新的茄子，两者边缘间距为6厘米",
        "在世界坐标 X=0.14米，Y=-6cm 处增加一只柠檬",
        "Create one eggplant on the table at world X=180 mm, Y=2 cm.",
        "可以帮我在桌子右上角加个紫色的茄子吗？",
        "帮忙往桌上新添一根茄子吧",
        "再添一个空的篮子，多谢",
        "请在桌面中央增加一个茄子",
        "想在柠檬的身边加个茄子。",
        "By the lemon, please add a purple eggplant.",
        "Add a purple eggplant to the right of the lemon, center distance 20 cm.",
    ]:
        yield "add", anchor if "柠檬" in line and "世界" not in line or "lemon" in line else "table", line
    for op, line in [
        ("update_properties", "把离柠檬最近的茄子改成绿色"),
        ("update_properties", "把距离柠檬最远的茄子改成白色"),
        ("remove", "删掉最靠近柠檬的茄子"),
        ("update_properties", "能不能帮我把蓝色茄子改成粉色？"),
        ("update_properties", "我想把左边的茄子换成黑色。"),
        ("remove", "劳驾，帮我删掉右边的蓝色茄子"),
        ("remove", "删除柠檬左侧的红色茄子"),
        ("update_properties", "Recolor the eggplant closest to the lemon orange."),
        ("remove", "Delete the eggplant farthest from the lemon."),
        ("remove", "可否帮我去掉桌上的蓝色茄子？"),
    ]:
        yield op, multi, line


def main():
    fx = Fixtures()
    planner = FastEdit(fx.app)
    results = []
    try:
        for i, (op, s, text) in enumerate(examples(fx), 1):
            raw = read(ROOT / "inputs/scenes" / (s + ".json"))
            tr = {}
            g, t = planner.parse(text, tr)
            rec = dict(op=op, scene=s, text=text, id=i, route=tr)
            ok = g["operation"] == op and g["lane"] == "edit"
            try:
                turn, fence, doc = planner.edit(text, op, t, validate_web_scene(raw), tr)
                rec.update(success=True, after=doc)
            except (ValueError, LookupError, RuntimeError, Abstain) as e:
                rec.update(success=False, reason=reason(e), detail=str(e)[:500])
            results.append(rec)
            print(
                i,
                "ok"
                if ok
                else (
                    g["domain"],
                    g["edit_top"],
                    str(round(g["domain_margin"], 2)),
                    str(round(g["edit_margin"], 2)),
                ),
                rec.get("reason"),
                tr.get("unresolved", ""),
                text,
                flush=True,
            )
    finally:
        from time import time_ns

        save(ROOT / "round3/development" / (str(time_ns()) + ".json"), results)
        planner.close()
        fx.close()


if __name__ == "__main__":
    main()
