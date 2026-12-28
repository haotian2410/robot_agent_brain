"""Development-only checks, distinct from the held-out labels."""

from paths46 import ROOT, lines, read, save
from fastedit_r2 import Revised
from robot_agent_brain.web.protocol import validate_web_scene
from runtime46 import reason
from slots46 import Abstain
from fixtures46 import Fixtures
from judge46 import Judge
from collections import Counter


def examples(fx):
    a = fx.make((55, "center", None))
    for label, specs in {
        "pass": [
            ("先给我加个柠檬", "empty"),
            ("再往桌面左边添加一个洋葱", "empty"),
            ("增加一个空的篮子吧", "table"),
            ("在桌子的后侧加一个空杯子", "table"),
            ("先在茄子右边新增一个紫色洋葱", a),
            ("在左侧再加个梨", "table"),
            ("把茄子改成橙色。", a),
            ("添加一个空木箱", "empty"),
            ("请在茄子旁边加一根香蕉", a),
            ("Add an empty mug, please.", "table"),
            ("First, put a new lemon on the desk.", "table"),
            ("Please add a new pear on the left of the eggplant.", a),
        ],
        "block": [
            ("先不要删掉茄子", a),
            ("删除茄子吗？", a),
            ("再删除它", a),
            ("再加一个", a),
            ("先加一个洋葱再加一根香蕉", a),
            ("清空桌子上的餐盘", a),
            ("先放个柠檬到杯子里", a),
            ("在空的茄子旁边增加一个柠檬", a),
            ("把那个改成绿色", a),
            ("先加一个空的香蕉", a),
            ("Add an empty pear.", "table"),
            ("Put a lemon next to the eggplant.", a),
            ("Add two more bottles.", "table"),
            ("把茄子挪到中间", a),
            ("Add one more.", a),
            ("把茄子改成两个", a),
            ("再加三个杯子", a),
            ("先把右边那个也改成白色", a),
            ("别再加梨了", a),
            ("能不能先不添加洋葱", a),
        ],
    }.items():
        for text, scene in specs:
            yield {"text": text, "scene": scene, "expect": label}


def main():
    fx = Fixtures()
    extra = list(examples(fx))
    fx.close()
    data = extra + lines(ROOT / "development.jsonl")
    judge = Judge()
    engine = Revised(judge.lab.svc.app)
    out = []
    try:
        for i, x in enumerate(data):
            doc = read(ROOT / "inputs/scenes" / (x["scene"] + ".json"))
            trace = {}
            accepted = False
            ok = True
            try:
                g, t = engine.parse(x["text"], trace)
                if g["lane"] == "edit":
                    _, _, after = engine.edit(
                        x["text"], g["operation"], t, validate_web_scene(doc), trace
                    )
                    accepted = True
                    if "want" in x:
                        match = judge.compare(doc, after, x["want"])
                        ok = match["correct"]
                        trace["check"] = match
                else:
                    trace["reason"] = g.get("reason") or g["lane"]
            except (ValueError, LookupError, Abstain) as err:
                trace["reason"] = reason(err)
            good = ok and (accepted == (x.get("expect") != "block"))
            out.append(dict(index=i, text=x["text"], passed=good, accepted=accepted, trace=trace))
            if not good:
                print(
                    i,
                    x["text"],
                    trace.get("reason"),
                    trace.get("unresolved"),
                    trace.get("check"),
                    flush=True,
                )
    finally:
        engine.close()
        judge.lab.close()
    print(Counter(r["passed"] for r in out))
    save(ROOT / "round2/dev/current.json", out)


if __name__ == "__main__":
    main()
