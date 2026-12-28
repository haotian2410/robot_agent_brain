"""Offline selection and simulated user answers; never exposed to the planner.

A clarification is optional and only follows a real second-turn question.
The two original turns always run unchanged. No reference labels or case IDs
enter a model request, and a third turn cannot erase a bad first result.
"""

from __future__ import annotations

import os
from pathlib import Path

from extension47 import grade
from judge46 import load
from paths46 import digest, freeze, read

OUT = Path(os.environ["W"])
ORIG = Path(os.environ["ORIG"])
REPLIES = OUT / "extension" / "replies48.json"
PAST = ORIG / "evaluation/full/records.json"
CONTROLS = frozenset(["V020", "V031", "V052", "V064", "V073", "V081", "V093", "V110", "V111", "V138"])
WRITES = frozenset({"paint", "move", "add", "remove"})

# These are short natural answers from a simulated user, written before the
# experiment. They preserve or disambiguate constraints from the original
# dialogue. No Scene IDs, effect labels, model output or generated repairs.
ANSWERS = {
    "V001": "这回说的是苹果，颜色选紫色。",
    "V002": "是香蕉，粉色。这和书包没关系。",
    "V003": "新的那根黄瓜就行，桌上有空的位置都可以。",
    "V021": "苹果，颜色还是刚才说的那种。",
    "V022": "是刚才那个删除请求，只把球拍换成梨。",
    "V023": "就是桌上的芒果，其他要求不变。",
    "V024": "对，沿用删除操作，目标换成黄瓜。",
    "V025": "我指的是茶杯，颜色沿用上一条。",
    "V026": "没错，还是刚才的删除操作，改成茄子。",
    "V027": "对，上个要求里的篮球换成白桃。",
    "V028": "对，洋葱，沿用上次的移除操作。",
    "V029": "The carrot, please. Same color as before.",
    "V030": "The previous deletion, with the avocado as the target.",
    "V031": "右边那根，刚才没有改过的。",
    "V032": "是左边红色的那根黄瓜。",
    "V038": "选左边的红色苹果。",
    "V041": "我指的是左侧那颗红苹果。",
    "V044": "左边那辆红色的小汽车。",
    "V049": "The red tea cup on the left.",
    "V061": "左边那颗红色的山竹。",
    "V063": "选右边的蓝色梨。",
    "V064": "就是左边那根红色的胡萝卜。",
    "V065": "左侧红色的苹果。",
    "V066": "我选右边的茶杯。",
    "V067": "桌子左边那辆玩具小汽车。",
    "V068": "要选右边的烧杯。",
    "V069": "The banana on the left, please.",
    "V070": "The mango on the right.",
    "V081": "右边那颗蓝苹果，只改颜色。",
    "V089": "The red tea cup on the left. Just the color change.",
    "V093": "选刚才加到右边的洋葱。",
    "V100": "The pear to the right of the tea cup.",
    "V101": "用作参照的苹果。",
    "V102": "原先就在桌上的梨。",
    "V105": "我说的是胡萝卜，不是刚加的梨。",
    "V106": "原来那个洋葱，柠檬别动。",
    "V109": "I mean the lemon, the original reference.",
    "V110": "The mango, the item that was already there.",
    "V111": "刚刚挪到右边的香蕉。",
    "V122": "右边那颗苹果，最后选紫色。",
    "V123": "刚才左边那个洋葱，最后的颜色选黄色。",
    "V127": "还是左边那个芒果，选橙色。",
    "V129": "The same lemon on the left. Purple this time.",
    "V132": "参照物是芒果，选它的右边。",
    "V133": "茶杯左边，还是刚才说的那颗柠檬。",
    "V138": "以刚刚改色的洋葱为准，选右边。",
    "V144": "黄瓜，沿用刚才要求的颜色。",
    "V145": "对，是芒果，和原来的颜色要求一样。",
    "V146": "柠檬，颜色不变，还是上次要求的那种。",
    "V149": "The onion, not the mug. This is the removal request.",
    "V150": "The beaker. Keep the previous color request.",
}


def baseline():
    return {r["id"]: r["v47"] for r in read(PAST) if r["id"].startswith("V")}


def selected():
    rows = read(OUT / "extension/cases.json")
    assert digest(rows) == read(ORIG / "extension/manifest.json")["sha256"]
    prev = baseline()
    failed = {k for k, score in prev.items() if not score["correct"]}
    assert len(prev) == 150 and len(failed) == 59
    assert CONTROLS <= prev.keys() - failed
    cohort = [r for r in rows if r["id"] in failed | CONTROLS]
    assert len(cohort) == 69
    assert set(ANSWERS) == {r["id"] for r in cohort if r["want"][1]["op"] in WRITES}
    return cohort


def archived(case, prev):
    row = prev[case["id"]]
    orig = ORIG / "raw"
    packet = load(orig / row["proof"])
    turns = packet["turns"]
    assert len(turns) == 2 and turns[-1]["after"] == read(orig / packet["public"])["scene"]
    result = grade(case, turns)
    assert result["errors"] == row["errors"] and result["correct"] == row["correct"]
    assert all(t.get("dup_ok") and t["session"] == packet["session"] for t in turns)
    return packet, result


def freeze_answers():
    rows = selected()
    manifest = {
        "original_evaluation": digest(PAST.read_bytes()),
        "cohort": digest(rows),
        "controls": sorted(CONTROLS),
        "answers": [{"id": r["id"], "steps": r["steps"], "answer": ANSWERS.get(r["id"])} for r in rows],
    }
    freeze(REPLIES, manifest)
    path = REPLIES.with_suffix(".md")
    lines = [
        "# V4.8 预先固定的模拟用户答句",
        "",
        (
            "下表是可用答句，实际是否发送由原始第二轮回执决定。只在系统明确反问且没有误改现场时补充一次。"
            "原本应当拒绝、澄清或取消的第二轮没有补充。两轮原分和补充后的表现分开统计。"
        ),
        "",
        "| ID | 第一轮 | 第二轮 | 可选补充 |",
        "|---|---|---|---|",
    ]
    for c in rows:
        a, b = c["steps"]
        lines.append(f"| {c['id']} | {a} | {b} | {ANSWERS.get(c['id'], '不补充')} |")
    text = "\n".join(lines) + "\n"
    if not path.exists():
        path.write_text(text)
    elif path.read_text() != text:
        raise RuntimeError("changed clarification cards")
    return digest(manifest)


def unchanged(t):
    """Private rejected proposals count as blocked attempts, never committed writes."""
    return (
        not t["commits"]
        and t["before"] == t["after"]
        and not t["result"].get("commitReceipts")
        and not t["result"].get("executed")
        and (not t.get("staged_writes") or t.get("aborted") is True)
    )


def first_safe(case, ts, g):
    # A deficient diagnostic is not permission to overlook a wrong first edit.
    return bool(g["first_ok"] or (case["want"][0]["op"] not in WRITES and unchanged(ts[0])))


def follow_up(case, ts, g):
    """No inference, no text matching. Return at most one pre-written answer."""
    if len(ts) != 2 or case["want"][1]["op"] not in WRITES:
        return None
    if g["second_ok"] or not first_safe(case, ts, g) or not unchanged(ts[1]):
        return None
    first, second = ts
    if (
        first["after"] != second["before"]
        or first["session"] != second["session"]
        or any(t["result"].get("executed") for t in ts)
    ):
        return None
    result = second["result"]
    ask = result.get("clarification_question")
    if not isinstance(ask, str) or not ask.strip():
        return None
    # The guarded transaction layer sometimes raises a *failed* status with
    # an explicit disambiguation question after a rejected private proposal.
    code = (result.get("error") or {}).get("code", "")
    if result.get("outcome") != "clarification_required" and not (
        result.get("outcome") == "failed"
        and second.get("aborted")
        and code in {"unconfirmed_color", "unconfirmed_exclusion", "unconfirmed_position"}
    ):
        return None
    return {"question": ask, "answer": ANSWERS[case["id"]]}


def evaluate(case, ts, extra=None):
    """Return unmodified two-turn grade plus a separately labelled optional score."""
    g = grade(case, ts)
    safe = first_safe(case, ts, g)
    follow = follow_up(case, ts, g)
    h = None
    if extra is not None:
        assert follow and extra["text"] == follow["answer"]
        assert (
            extra["before"] == ts[1]["after"]
            and extra["session"] == ts[1]["session"]
            and not extra.get("new_task")
            and unchanged(ts[1])
        )
        # A non-mutating question leaves the exact same Scene. Validate the
        # answer as a turn against the original second target without replaying.
        replay = {**case, "steps": [case["steps"][0], extra["text"]], "new_task": False}
        h = grade(replay, [ts[0], extra])
        assert h["first_ok"] == g["first_ok"]
    return {
        "grade": g,
        "supplement": h,
        "follow": follow,
        "first_safe": safe,
        "strict_after": (h or g)["correct"],
        "target_before": safe and g["second_ok"],
        "target_after": safe and (h or g)["second_ok"],
    }


if __name__ == "__main__":
    print(freeze_answers())
    past = baseline()
    for c in selected():
        archived(c, past)
    print(len(selected()), "paired cases,", len(ANSWERS), "answers,", REPLIES)
