"""Reconstruct the first blocking decision from original logs. Evaluation only."""

from collections import Counter

from benchmark45 import getgate, input_context, load
from protocol45 import match_local
from shared45 import MODES, R, freeze, read, rows

from transfer.paths import OUT

TITLE = {
    "task": "五分类首选其他技能或常规流程",
    "margin": "五分类分差不足",
    "domain": "四分类首选编辑或布局",
    "domain_margin": "四分类机器人分差不足",
    "guard": "动作授权冲突",
    "unresolved_mentions": "未找到两个对象短语",
    "relation_unresolved": "最终关系缺失",
    "ambiguous_instance": "无法唯一绑定",
    "complex_instruction": "被判为复杂指令",
    "near_support_unconfirmed": "无可确认的相邻支撑面",
    "correct": "正确",
    "mismatch": "误收",
}


def why(g, r):
    if r["status"] == "gate":
        if g["raw_task"] != "PickAndPlace":
            return "task"
        if g["margin"] < 0.12:
            return "margin"
        if g.get("domain", "robot_task") != "robot_task":
            return "domain"
        if g.get("domain_margin", 1) < 0.30:
            return "domain_margin"
        assert g["guard"]
        return "guard"
    if r["accepted"]:
        return "correct" if r["correct"] else "mismatch"
    return r["error"]


def alignment(case, mode, obs):
    gold = case["modes"][mode]
    want = gold["expected"]
    mapped = [
        (i, i["id"] if mode == "sim_truth" else match_local(i, gold["objects"]))
        for i in obs["objects"]
    ]
    hits = {k: [o for o, gid in mapped if gid == want[k]] for k in ("s", "d")}
    return hits


def breakdown():
    cs = {
        c["id"]: c
        for c in rows("eval")
        if c["category"] in ("inside", "on", "left", "right", "front", "behind", "near")
    }
    assert len(cs) == 100
    idx = {
        (x["mode"], x["id"], x["head"]): x
        for x in load("stanza", "eval")
        if x["id"] in cs
    }
    details = []
    stats = {}
    for m in MODES:
        for k, c in cs.items():
            r = idx[m, k, "single"]
            oracle = idx[m, k, "oracle"]
            g = getgate("eval", c, m)["single"]
            ev = c["modes"][m]
            obs = input_context(c, m)
            hits = alignment(c, m, obs)
            code = why(g, r)
            details.append(
                {
                    "id": k,
                    "mode": m,
                    "text": c["text"],
                    "expected": ev["expected"],
                    "category": c["category"],
                    "gate": g,
                    "code": code,
                    "reason": TITLE[code],
                    "oracle_correct": oracle["correct"],
                    "oracle_accepted": oracle["accepted"],
                    "oracle_error": oracle["error"],
                    "oracle_args": oracle.get("args"),
                    "oracle_diff": oracle.get("diff"),
                    "status": r["status"],
                    "accepted": r["accepted"],
                    "correct": r["correct"],
                    "args": r.get("args"),
                    "diff": r.get("diff"),
                    "matched": {
                        t: [o["label"] for o in objects] for t, objects in hits.items()
                    },
                    "paired": all(hits.values()),
                    "raw_candidates": obs["objects"],
                    "path": ev["image"],
                    "evidence": oracle["evidence"],
                    "trace": read(R / oracle["evidence"])["trace"],
                }
            )
        a = [x for x in details if x["mode"] == m]
        gated = [x for x in a if x["status"] == "gate"]
        stats[m] = {
            "counts": Counter(i["code"] for i in a),
            "by_code": {
                v: [i["id"] for i in a if i["code"] == v]
                for v in {i["code"] for i in a}
            },
            "passed": 100 - len(gated),
            "correct_task": sum(i["gate"]["authorized"] == "PickAndPlace" for i in a),
            "authorized_wrong": [
                i["id"]
                for i in a
                if i["gate"]["authorized"] not in ("PickAndPlace", "standard")
            ],
            "oracle_correct": sum(i["oracle_correct"] for i in a),
            "oracle_if_blocked": sum(i["oracle_correct"] for i in gated),
            "oracle_wrong_if_blocked": [
                i["id"]
                for i in gated
                if i["oracle_accepted"] and not i["oracle_correct"]
            ],
            "paired_boxes": sum(i["paired"] for i in a),
            "misses_with_boxes": sum(
                i["paired"] and i["code"] == "unresolved_mentions" for i in a
            ),
        }
    for loc, data in [("breakdown.json", stats), ("trace.json", details)]:
        freeze(OUT / "baseline" / loc, data)
    return stats


if __name__ == "__main__":
    print(breakdown())
