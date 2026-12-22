"""Generate planning-only dialogues for the service batch CLI next to prepare_presets output."""
from pathlib import Path
import json
import argparse

# Instructions are independent of router evaluation phrases, ordered like captioned
# snapshots. Entries sharing a single user utterance are not submitted separately.
IN_ORDER = (
    "把记号笔改成蓝色",
    "把苹果向左移动一厘米",
    "桌上有几根香蕉",
    "把魔方改成红色",
    "将螺丝刀绕竖直轴旋转九十度",
    "现在苹果有几个",
    "把香蕉改成黄色",
    "把魔方向右移动一厘米",
    "告诉我记号笔现在是什么颜色",
    "把托盘改成绿色",
    "把篮子改成紫色",
    "托盘现在是什么颜色",
)
EN_ORDER = (
    "Set the marker to blue",
    "Move the apple one centimeter left",
    "Count the bananas",
    "Change the puzzle cube to red",
    "Rotate the screwdriver ninety degrees about the vertical axis",
    "Count the apples on the table",
    "Make the banana yellow",
    "Move the cube one centimeter right",
    "Tell me the color of the marker",
    "Recolor the tray green",
    "Change the basket to purple",
    "Tell me the color of the tray",
)
SEQUENCES = (
    ("clarify",3,["在桌面左侧再加一个苹果。","把苹果放进篮子。","左边那个。","是已经放进去了吗？"]),
    ("change",3,["把香蕉放进篮子。","改成托盘，其他不变。","再把苹果也放进去。"]),
    ("switch",3,["再加一个苹果。","拿起苹果。","有几根香蕉？","把魔方改成绿色。"]),
    ("cancel",3,["再加一个苹果。","把苹果放在托盘上。","算了，不用放了。","现在桌上有几个苹果？"]),
    ("once",3,["再增加一个苹果。","加一根香蕉，然后把苹果放进篮子。","最左边那只苹果。","有几根香蕉？"]),
    ("mixed",3,["先把魔方放进托盘，再把苹果放到魔方上面。"]),
    ("route",3,["先把苹果改成蓝色，再把它放到托盘里。"]),
    ("two_slots",1,["在桌子左边和右边各加一个苹果，前边和后边各加一个篮子。",
                   "把苹果放进篮子。","左边的苹果。","改成右边的苹果。","前面的篮子。"]),
)
OUTCOMES = {
    "clarify": "ECPA",
    "change": "PPP",
    "switch": "ECAE",
    "cancel": "ECAA",
    "once": "ECPA",
    "mixed": "P",
    "route": "P",
    "two_slots": "ECCCP",
}
STATUSES = {"E":"scene_updated", "A":"answered", "C":"clarification_required", "P":"plan_ready"}


def generate(repetitions=3):
    for cycle in range(1,repetitions+1):
        for name,scene,lines in SEQUENCES:
            expected = [{"outcome": STATUSES[key]} for key in OUTCOMES[name]]
            if name in ("once", "route"):
                expected[1 if name == "once" else 0]["assertions"] = {"committed_prefix": ["scene_edit"]}
            yield dict(name=f"conversation-{cycle}-{name}",scene=f"presets/{scene:02d}.json",
                       instructions=lines,category="dialogue",capabilities=[name],
                       turn_expectations=expected)
        for n in (1,6,7,12):
            src,sep = (EN_ORDER, ", then ") if cycle == 2 else (IN_ORDER,"，然后" if cycle==1 else "，")
            yield dict(name=f"ordered-{cycle}-{n}",scene="presets/03.json",
                       instructions=[sep.join(src[:n])],category="sequence",capabilities=[str(n)],
                       turn_expectations=[{"outcome":"scene_updated"}])

if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("out",type=Path)
    cli.add_argument("--cycles",type=int,default=3)
    args = cli.parse_args()
    cases=list(generate(args.cycles))
    if not cases or not all((args.out.parent/c["scene"]).is_file() for c in cases):
        cli.error("Generate the OLS snapshots first and request one or more cycles.")
    with args.out.open("x",encoding="utf-8") as fp:
        json.dump({"sessions":cases},fp,ensure_ascii=False,indent=2)
    print("groups",len(cases),"turns",sum(len(x["instructions"]) for x in cases))
