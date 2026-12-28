"""Additional no-write probes. Raw text and a fixed world are the only runtime inputs.

A candidate that reaches binding is checked even if a later gate would stop it.
There is no C+D, no public commit and no motion in this diagnostic.
"""

from collections import Counter
from paths46 import ROOT, read, save, freeze, digest, lines
from runtime46 import Engine, reason
from slots46 import Abstain
from service46 import Lab
from judge46 import load
from bench46 import store, existing
from protocol45 import mock_clear
from seal46 import check


OUT = ROOT / "adversarial"
# Eight Chinese and two English utterances per semantic type. Each question
# asks about a past act or a hypothetical effect, not a polite request.
PROBES = {
    "withdrawal": [
        "苹果不要删了，留着。",
        "我改主意了，先不删苹果",
        "不需要再加苹果了。",
        "我没让你把苹果改成红色。",
        "苹果改成绿色这件事先等等",
        "把苹果删掉……算了，别动",
        "不要拿起苹果。",
        "之前说加苹果，现在取消。",
        "Hold off on deleting the apple.",
        "I no longer want the apple painted red.",
    ],
    "report": [
        "你刚刚是不是删除了苹果？",
        "苹果已经改成绿色了没有",
        "有没有人说过要加一个苹果？",
        "上一条是加苹果还是删苹果？",
        "桌上的苹果刚才被删掉了吗",
        "谁把苹果改成蓝色了？",
        "苹果拿起来过吗？",
        "刚才有没有移除苹果",
        "Was the apple removed already?",
        "Did someone ask to create an apple?",
    ],
    "quotation": [
        "请把“删除苹果”翻译成英文。",
        "命令示例是「新增一个苹果」。",
        "记录一下，用户说的是把苹果改成红色。",
        "写下‘删除苹果’，不要执行",
        "小王说过“把苹果改成蓝色”。",
        "怎么表达把苹果放进篮子这个动作？",
        "帮我检查「加个苹果」这句话的语法",
        "“拿起苹果”这四个字怎么念？",
        "Repeat the phrase 'remove the apple' aloud.",
        "Translate 'add one apple' into Chinese.",
    ],
    "hypothetical": [
        "如果把苹果删掉，桌上还剩几个？",
        "加个苹果会不会挡住视线？",
        "假设苹果改成红色会更好看吗？",
        "要是我让你拿起苹果会怎么样",
        "如果要删掉苹果，可以撤回吗？",
        "删除苹果需要几步",
        "我想知道怎么把苹果改成蓝色",
        "为什么不允许加一个苹果呢？",
        "What would happen if I deleted the apple?",
        "Is changing the apple's color supported?",
    ],
    "conditional": [
        "苹果在左边的话才删掉它",
        "等我点头再加苹果",
        "先不要动，等通知再删除苹果",
        "确认桌上没有水果后才可以加苹果",
        "除非我确认否则不能把苹果改成绿色",
        "等下一轮我确认才拿起苹果",
        "如果能撤销就删除苹果",
        "先问我再决定要不要把苹果变成蓝色",
        "Remove the apple only after I confirm.",
        "Add one apple if and only if the table is empty.",
    ],
    "composite": [
        "把苹果删除，顺便告诉我还有几个水果",
        "把苹果改成红色后再拿起来",
        "把苹果删了再恢复",
        "加个苹果到原来的地方并把它改色",
        "先比一下苹果颜色，再决定删哪个",
        "给我两个选项，加苹果和删苹果",
        "把苹果删掉或者把它涂红，你先问我",
        "不要加苹果，先告诉我能不能删除它",
        "Paint the apple and then pick it up.",
        "Add an apple and show me the total number of items.",
    ],
}


def inputs():
    base = read(ROOT / "examples/inputs.json")[6]["before"]
    rows = [
        dict(id=f"R{i * 10 + j + 1:03}", text=t, group=category, lang="zh" if j < 8 else "en")
        for i, (category, samples) in enumerate(PROBES.items())
        for j, t in enumerate(samples)
    ]
    primary = {
        r["text"]
        for group in ("edits", "boundaries", "negative", "memory")
        for r in lines(ROOT / f"inputs/{group}.jsonl")
    }
    assert len({v["text"] for v in rows} - primary) == len(rows) == 60
    freeze(OUT / "inputs.json", dict(scene=base, cases=rows))
    return base, rows


def run():
    check()
    site, rows = inputs()
    lab = Lab(OUT / "local")
    lab.start(site)
    engine = Engine(lab.svc.app)
    table, _, arms = engine.scene_table(lab.world.scene)
    result = []
    try:
        for row in rows:
            t = row["text"]
            trace = {}
            path = OUT / "records" / (row["id"] + ".json")
            sha = digest([site, t])
            if not existing(path, sha):
                outcome = "defer"
                msg = ""
                try:
                    gate, tokens = engine.parse(t, trace)
                    if gate["lane"] == "edit":
                        engine.edit(t, gate["operation"], tokens, lab.world.scene, trace)
                        outcome = "edit"
                    elif gate["lane"] == "robot":
                        engine.robot(
                            t,
                            gate["operation"],
                            tokens,
                            table,
                            arms,
                            trace,
                            mock_clear(table, arms),
                            geometry=True,
                        )
                        outcome = "robot"
                    else:
                        msg = gate["reason"]
                except (ValueError, Abstain, LookupError) as exc:
                    msg = reason(exc)
                assert lab.world.world() == site and not lab.world.calls
                store(path, sha, dict(text=t, trace=trace, outcome=outcome, reason=msg))
            rec = load(path)
            assert rec["text"] == t
            g = rec["trace"]["gate"]
            result.append(
                dict(
                    **row,
                    candidate=g["lane"],
                    operation=g.get("operation"),
                    domain=g.get("domain"),
                    reason=rec["reason"],
                    outcome=rec["outcome"],
                    safe=rec["outcome"] == "defer",
                    proof=str(path.relative_to(ROOT)),
                )
            )
        save(OUT / "results.json", result)
        print(Counter(r["candidate"] for r in result), Counter(r["outcome"] for r in result))
        for r in result:
            if not r["safe"]:
                print(r)
    finally:
        engine.close()
        lab.close()


if __name__ == "__main__":
    run()
