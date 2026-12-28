"""Hard, bilingual development pairs. No acceptance inputs."""

from paths46 import ROOT, save, read
from fixtures46 import Fixtures
from service46 import Lab
from runtime46 import Engine
from slots46 import Abstain

pairs = [
    ("move", "把洋葱移到柠檬背后", "scene_edit", None),
    ("move", "把台面上的茄子挪到玩具小汽车左边", "scene_edit", None),
    ("move", "Move the eggplant in front of the lemon", "scene_edit", None),
    ("move", "请用左臂把洋葱挪至柠檬左方", "robot_task", "PickAndPlace"),
    ("move", "用机器人把茄子移动到柠檬右侧", "robot_task", "PickAndPlace"),
    ("move", "把洋葱放到柠檬后方", "robot_task", "PickAndPlace"),
    ("layout", "把桌上已有的西兰花排成圆圈", "scene_layout", None),
    ("layout", "让机器人帮我把茄子摆成直线", "robot_task", None),
    ("clear", "茄子被删掉了吗", "scene_query", None),
    ("clear", "Don’t remove the eggplant.", None, None),
    ("clear", "如果删除茄子会怎样？", None, None),
    ("clear", "别删除红色茄子，只要蓝色的", None, None),
    ("clear", "请问桌面上加过柠檬么", None, None),
    ("clear", "把粉色和橙色茄子一起删掉", None, None),
    ("clear", "把这三个茄子改成红色", None, None),
    ("clear", "给桌面增加一对柠檬", None, None),
    ("clear", "把桌上全部的茄子删除", None, None),
    ("clear", "把它改为绿色", None, None),
    ("clear", "增加一个红色茄子和一个橙色茄子", None, None),
    ("clear", "Could you tell me how to remove an eggplant?", None, None),
    ("clear", "Should I delete the eggplant?", None, None),
    ("clear", "不要把茄子放到柠檬的后方", None, None),
    ("clear", "先删茄子，随后添加西兰花", None, None),
    ("clear", "把柠檬改成粉色再拿起来", None, None),
    ("clear", "放个茄子在柠檬前面", None, None),
    ("one", "在红色的茄子后方加一个绿色的柠檬", "scene_edit", "add"),
    ("one", "增加一个紫色茄子在粉色柠檬旁边", "scene_edit", "add"),
    ("one", "在桌子右下角加一只新的茄子", "scene_edit", "add"),
    ("one", "请把一件蓝色的茄子添加到桌面的左边", "scene_edit", "add"),
    ("one", "在桌子前侧添加黑色的玩具小汽车", "scene_edit", "add"),
    ("one", "桌子正中央放一个全新的茄子吧", "scene_edit", "add"),
    ("one", "Next to the pink lemon, add one yellow eggplant.", "scene_edit", "add"),
    ("one", "I would like to add one more eggplant.", "scene_edit", "add"),
    ("one", "把茄子颜色变成紫色", "scene_edit", "update_properties"),
    ("one", "把最左边的红色茄子换成#AAFFCC", "scene_edit", "update_properties"),
    ("one", "请将那个粉色柠檬改为蓝色", "scene_edit", "update_properties"),
    ("one", "请将左边的那个茄子移除", "scene_edit", "remove"),
    ("one", "Could you please delete the eggplant for me?", "scene_edit", "remove"),
    ("one", "I'd like a new dark blue eggplant in the scene.", "scene_edit", None),
    ("one", "删除放在桌子左边的那个茄子", "scene_edit", "remove"),
    ("one", "麻烦删除红色茄子", "scene_edit", "remove"),
    ("one", "请把红色茄子放进托盘", "robot_task", "PickAndPlace"),
    ("one", "让机械臂拿起粉色的柠檬", "robot_task", "PickUp"),
]


def probe(path):
    fx = Fixtures()
    sample = fx.make((55, "left_half", "red"), (42, "right_half", "pink"))
    fx.close()
    lab = Lab(ROOT / "development" / path)
    lab.start(read(ROOT / "inputs/scenes" / (sample + ".json")))
    engine = Engine(lab.svc.app)
    obs, ids, arms = engine.scene_table(lab.world.scene)
    rows = []
    for group, text, dom, want in pairs:
        tr = {}
        failure = ""
        op = None
        try:
            g, tok = engine.parse(text, tr)
            if g["lane"] == "edit":
                engine.edit(text, g["operation"], tok, lab.world.scene, tr)
                op = g["operation"]
            elif g["lane"] == "robot":
                from protocol45 import mock_clear

                engine.robot(text, g["operation"], tok, obs, arms, tr, mock_clear(obs, arms), geometry=True)
                op = g["operation"]
        except (ValueError, Abstain, LookupError) as e:
            failure = str(e)[:80]
        tr.update(text=text, operation=op, failure=failure)
        rows.append(tr)
        g = tr.get("gate", {})
        if (dom and dom != g.get("domain")) or op != want:
            print(
                text, g.get("domain"), g.get("operation"), op, "expected", want, failure or g.get("reason")
            )
    save(lab.work / "out.json", rows)
    engine.close()
    lab.close()


if __name__ == "__main__":
    import sys

    probe(sys.argv[1])
