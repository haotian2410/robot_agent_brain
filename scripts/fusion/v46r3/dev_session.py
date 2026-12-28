"""End to end development, distinct from both holdouts."""

from paths46 import ROOT, read, save
from fastedit_r3 import FastEdit
from guard_r3 import LocalLab, WithEvidence
from fixtures46 import Fixtures
from time import time_ns
from bench46 import warm


def run():
    folder = ROOT / "round3/dev" / str(time_ns())
    lab = LocalLab(folder)
    fx = Fixtures()
    planner = FastEdit(lab.svc.app)
    warm(planner, lab, folder)
    mono = fx.make((55, "left_half", "purple"), (42, "right_half", "yellow"))
    same = fx.make((55, "left_half", "purple"), (55, "right_half", "blue"))
    one = fx.make((55, "left_half", None))
    trials = [
        (mono, ["把紫色的茄子移到柠檬左边。", "给它改成棕色"]),
        (mono, ["帮我把茄子挪到桌子正中央吧"]),
        (mono, ["把茄子往右移动30毫米"]),
        (mono, ["Move the eggplant to the left of the lemon."]),
        (mono, ["将茄子移到世界坐标 X=8cm，Y=-20毫米。"]),
        (mono, ["在黄色的柠檬左边加一个红色茄子，中心相距23厘米"]),
        (mono, ["贴着黄色的柠檬左边加一个茄子"]),
        (same, ["把蓝色的茄子挪到桌面后半区"]),
        (same, ["把蓝色的茄子改成白色", "再把另一个茄子改成绿色"]),
        ("empty", ["请在世界坐标 X=14 厘米、Y=-5 厘米的位置新增蓝色的茄子"]),
        ("table", ["Create a red eggplant at world (8, 12) cm on the table."]),
        (one, ["删掉红色的茄子"]),
        (one, ["把另一个茄子改成黄色"]),
        (one, ["把蓝色茄子改成绿色"]),
        (one, ["把茄子挪到世界坐标 X=6厘米"]),
        ("table", ["在世界坐标 X=3米 Y=1米处新建一个茄子"]),
        (mono, ["别把茄子移到柠檬左边"]),
        (mono, ["把茄子放到柠檬旁边"]),
    ]
    try:
        for i, (sc, texts) in enumerate(trials, 1):
            lab.start(read(ROOT / "inputs/scenes" / (sc + ".json")))
            for j, text in enumerate(texts):
                hook = WithEvidence(lab, planner)
                ev = lab.turn(text, hook=hook, retry=True)
                tr = hook.trace
                ev["route"] = tr
                save(folder / f"case-{i}-{j}.json", ev)
                r = ev["result"]
                print(
                    i,
                    text,
                    ev["commits"],
                    tr.get("lane"),
                    tr.get("reason", ""),
                    tr.get("detail", "")[:110],
                    (r.get("error") or {}).get("code"),
                    str(r.get("reply"))[:90],
                    flush=True,
                )
    finally:
        fx.close()
        planner.close()
        lab.close()


if __name__ == "__main__":
    run()
