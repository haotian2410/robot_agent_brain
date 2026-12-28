"""Frozen V4.7 dialogues and V4.8 targeted subset. Evaluation data only."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from cohort48 import ANSWERS as OLD_ANSWERS
from cohort48 import ORIG, OUT, WRITES, unchanged
from paths46 import digest, freeze, read
from replay47 import cases

PREV = Path(os.environ["PREV48"])
REPLIES = OUT / "extension/replies49.json"
PAST = ORIG / "evaluation/full/records.json"

# All phrases are independent simulated-user test data, not model input until a
# real question is received. Retain every V4.8 phrase verbatim. No answer is
# offered for legitimate ambiguity (3+ candidates) or a repeated missing lookup.
NEW_ANSWERS = {
    "V004": "说的是洋葱，删掉它。",
    "V005": "茄子，桌面右半边。",
    "V006": "胡萝卜，白色。",
    "V007": "想加一个新的红苹果。",
    "V008": "玩具小汽车，移到左半边。",
    "V009": "The pear, in orange.",
    "V010": "A new apple, anywhere on the table.",
    "V033": "没动过的左边那只茶杯。",
    "V034": "我说的是右侧蓝色的小汽车。",
    "V035": "右边的那颗梨。",
    "V036": "左边的红色烧杯。",
    "V037": "右边的蓝色香蕉。",
    "V039": "The blue eggplant on the right.",
    "V040": "The red mango on the left.",
    "V042": "右边那根蓝香蕉。",
    "V043": "右侧蓝色烧杯。",
    "V045": "右侧的蓝色茄子。",
    "V046": "左边红色的那根。",
    "V047": "右边那颗蓝色牛油果。",
    "V048": "左侧红色山竹。",
    "V050": "The blue carrot on the right.",
    "V062": "右侧的蓝色黄瓜。",
    "V082": "新加一个苹果，不用改色了。",
    "V083": "红色的芒果，我只想删掉它。",
    "V084": "新加一根香蕉，别动柠檬。",
    "V085": "右边那根蓝色黄瓜。",
    "V086": "左边那根红色胡萝卜，只改色。",
    "V087": "删除右边那颗蓝色梨。",
    "V088": "一个新梨，放桌上就好。",
    "V090": "A new lemon on the table.",
    "V091": "苹果右边那颗梨。",
    "V092": "柠檬左边新加的苹果。",
    "V094": "芒果左边那根香蕉。",
    "V095": "香蕉右侧新加的柠檬。",
    "V096": "烧杯左边的茶杯。",
    "V097": "梨右边刚加的茄子。",
    "V098": "黄瓜左侧的胡萝卜。",
    "V099": "The apple on the left of the onion.",
    "V103": "原本的茄子。",
    "V104": "作为参照的黄瓜。",
    "V107": "参照物是茶杯。",
    "V108": "我说的是香蕉。",
    "V112": "桌子左边刚移动过的苹果。",
    "V113": "刚挪到右边的梨。",
    "V114": "左边那根胡萝卜。",
    "V115": "桌面右侧的茶杯。",
    "V116": "左侧那个洋葱。",
    "V117": "刚挪过的烧杯。",
    "V118": "桌子左侧的黄瓜。",
    "V119": "The eggplant that moved to the left.",
    "V120": "The mango on the left.",
    "V121": "左边刚改过的黄瓜，白色。",
    "V124": "右边现在是绿色的茄子，改黑色。",
    "V125": "选刚才改成绿色的茶杯，改粉色。",
    "V126": "右侧的胡萝卜，棕色。",
    "V128": "右边刚改过的香蕉，用 #3478AC。",
    "V130": "The beaker that just turned green, now in white.",
    "V131": "以苹果为参照，放在它左边。",
    "V134": "在蓝色梨右侧。",
    "V135": "胡萝卜左侧。",
    "V136": "以刚才改色的香蕉为准，放右边。",
    "V137": "参照物是黄瓜，放左侧。",
    "V139": "On the left of the lemon.",
    "V140": "To the right of the blue eggplant.",
    "V141": "是苹果，绿色。",
    "V142": "删掉蓝色的香蕉，马克杯别动。",
    "V143": "梨，桌面左半边。",
    "U001": "移到左边的芒果。",
    "U002": "请选右半区那根黄瓜。",
    "U003": "刚移到右后角的胡萝卜。",
    "U004": "左前方那个茶杯。",
    "U005": "The avocado I moved to the left.",
    "U006": "没被移动过的芒果。",
    "U007": "没移动过的那根胡萝卜。",
    "U008": "没移到中央的山竹。",
    "U009": "另一只没动过的烧杯。",
    "U010": "The cucumber I did not move.",
}
assert OLD_ANSWERS.keys().isdisjoint(NEW_ANSWERS)
CANCEL = {"zh": "取消。", "en": "Cancel it."}
MEMORY = {
    "focus": ("刚才新增的那个，改为绿色。", "The newly added one. Green."),
    "restart": ("就是刚加的那个，删掉它。", "Delete the one just added."),
    "revise": ("还是刚改色的那个，这次黄色。", "The same one, yellow this time."),
    "clarify": ("右侧蓝色的那一个。", "The blue one on the right."),
    "fresh": ("蓝色那个，这次只删除。", "Delete only the blue one."),
    "missing": ("桌上原来有的那个，绿色。", "The one already there, green."),
    "append": ("参考刚刚新增的物体，选它右侧。", "To the right of the one just added."),
}


@lru_cache
def priority_ids():
    summary = read(PREV / "report.json")["supplemental_confirmation"]
    pending = frozenset(summary["pending_including_confirmations"])
    assert len(pending) == 15
    return pending


@lru_cache
def selected():
    rows = cases(True)
    assert digest(rows) == read(ORIG / "audit/full.json")["inputs"]
    assert priority_ids() <= {c["id"] for c in rows}
    return rows


def operation(c):
    if isinstance(c["want"], list):
        return c["want"][1]["op"]
    return "cancel" if c["group"] == "cancel" else "write"


def answer(c):
    op = operation(c)
    if op == "cancel":
        return CANCEL[c["lang"]]
    if op not in WRITES | {"write"}:
        return None
    if c["id"].startswith("M"):
        return MEMORY[c["group"]][c["lang"] == "en"]
    return (NEW_ANSWERS | OLD_ANSWERS)[c["id"]]


def freeze_answers():
    values = selected()
    old_answers = read(PREV / "extension/replies48.json")["answers"]
    assert {x["id"]: x["answer"] for x in old_answers if x["answer"]} == OLD_ANSWERS
    rows = [{"id": c["id"], "steps": c["steps"], "answer": answer(c)} for c in values]
    manifest = {
        "original_evaluation": digest(PAST.read_bytes()),
        "cohort": digest(values),
        "priority": sorted(priority_ids()),
        "answers": rows,
    }
    freeze(REPLIES, manifest)
    markdown = [
        "# 多轮测试的预设答句",
        "",
        "前两轮与 V4.7 相同。只有实际收到追问并且没有误写时才能追加一次模拟回答。取消确认单列。",
        "",
        "|编号|第一轮|第二轮|可选澄清|",
        "|---|---|---|---|",
    ]
    for r in rows:
        a, b = r["steps"]
        markdown.append(f"|{r['id']}|{a}|{b}|{r['answer'] or '无'}|")
    path = REPLIES.with_suffix(".md")
    body = "\n".join(markdown) + "\n"
    if not path.exists():
        path.write_text(body)
    assert path.read_text() == body
    return digest(manifest)


def follow_up(c, ts):
    """At most one explicit answer. Never send an extra command after a write."""
    from extension47 import grade

    a, b = ts
    reply = answer(c)
    if not reply or a["session"] != b["session"] or a["after"] != b["before"]:
        return None
    if not unchanged(b) or a["result"].get("executed"):
        return None
    result = b["result"]
    question = result.get("clarification_question")
    if not isinstance(question, str) or not question.strip():
        return None
    code = (result.get("error") or {}).get("code")
    if result.get("outcome") != "clarification_required" and not (
        result.get("outcome") == "failed"
        and b.get("aborted")
        and code
        in {"unconfirmed_color", "unconfirmed_exclusion", "unconfirmed_position"}
    ):
        return None
    if isinstance(c["want"], list):
        g = grade(c, ts)
        if g["second_ok"] or not (
            g["first_ok"] or (c["want"][0]["op"] not in WRITES and unchanged(a))
        ):
            return None
    else:
        # Preserve the older M/U suites' original two-turn contract. Optional
        # follow-ups are separately scored and never repair a first-turn error.
        if c["want"].get("keep_first"):
            if not unchanged(a):
                return None
        elif a["commits"] != 1:
            return None
    if operation(c) == "cancel":
        # A generic request to identify a missing target is not a request
        # for consent to cancel. Use the declared C+D action, not text parsing.
        decision = (b.get("route", {}).get("context47") or {}).get("decision")
        if not unchanged(a) or decision not in {"cancel", "withdraw_pending"}:
            return None
    return {
        "question": question,
        "answer": reply,
        "kind": "cancel" if operation(c) == "cancel" else "edit",
    }


if __name__ == "__main__":
    print("200 original pairs,", len(priority_ids()), "priority,", freeze_answers())
