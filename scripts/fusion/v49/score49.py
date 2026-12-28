"""Independent receipt-based scores for the V4.9 priority and full runs."""

from __future__ import annotations

import argparse
from collections import Counter

from assess_r3 import examine_movement
from bench46 import existing
from cohort49 import (
    ORIG,
    OUT,
    PAST,
    PREV,
    follow_up,
    freeze_answers,
    priority_ids,
    selected,
)
from extension47 import _grade_turn, grade
from judge46 import Judge, load
from paths46 import ROOT, digest, read, save
from replay48 import validate
from replay49 import CD, LOCK, RECORDS, check_packet, record_key, signature
from review46 import compact, issue, stats
from score47 import details, stats_many
from score48 import safety


def memory_errors(c, turns, judge):
    """Independent first-turn checks augment V4.6 memory's final-scene labels.

    The original restart fixtures expected an empty table after a deletion
    without specifying the first asset. Use the ordered, aligned focus labels
    from the same immutable matrix to check the first addition in those rows.
    """
    a, b = turns
    group, expected = c["group"], c["want"]
    first, second = [], []
    if expected["keep_first"]:
        first.extend(
            _grade_turn(a, {"op": "missing" if group == "missing" else "clarify"})
        )
    elif group == "revise":
        first.extend(_grade_turn(a, {"op": "paint", "id": 8, "hex": "#0000FF"}))
    else:
        if group == "restart":
            aligned = [r for r in selected() if r["group"] == group]
            focus = [r for r in selected() if r["group"] == "focus"]
            model = focus[aligned.index(c)]["want"]["final"]["8"][0]
        else:
            model = expected["final"]["8"][0]
        first.extend(
            judge.compare(
                a["before"], a["after"], {"operation": "add", "asset": model}, a
            )["errors"]
        )
    if group == "cancel":
        want = {"op": "cancel"}
    elif group in {"restart", "fresh"}:
        want = {"op": "remove", "id": 8 if group == "restart" else 9}
    elif expected["right_of"]:
        want = {
            "op": "add",
            "id": 9,
            "side": "right",
            "ref": 8,
            "model": expected["final"]["9"][0],
            "hex": None,
        }
    else:
        obj = 9 if group == "clarify" else 8
        want = {"op": "paint", "id": obj, "hex": expected["final"][str(obj)][1]}
    second.extend(_grade_turn(b, want))
    if compact(b["after"]) != {int(n): tuple(v) for n, v in expected["final"].items()}:
        second.append("wrong_final_state")
    if expected["follow_up"] and b["route"]["lane"] in ("edit", "robot"):
        second.append("context_bypassed")
    return first, second


def grade_pair(c, pair, judge):
    if c["id"].startswith("V"):
        return grade(c, pair)
    if c["id"].startswith("M"):
        a, b = memory_errors(c, pair, judge)
    else:
        first, last = pair
        _, a = examine_movement(judge, first, c["want"]["first"])
        b = judge.compare(last["before"], last["after"], c["want"]["second"], last)[
            "errors"
        ]
        if last["route"]["lane"] in ("edit", "robot"):
            b.append("context_bypass")
    errors = [
        f"第{n}轮 {err}" for n, entries in enumerate((a, b), 1) for err in entries
    ]
    return {
        "first_ok": not a,
        "second_ok": not b,
        "correct": not errors,
        "errors": errors,
        "observed_status": [issue(t) for t in pair],
    }


def evaluate(c, packet, judge):
    pair, ex = packet["turns"], packet.get("extra")
    g = grade_pair(c, pair, judge)
    h = None
    if ex:
        expected = follow_up(c, pair)
        assert expected and ex["text"] == expected["answer"] and not ex.get("new_task")
        assert not pair[1]["commits"] and pair[1]["before"] == pair[1]["after"]
        assert ex["session"] == pair[1]["session"] and ex["before"] == pair[1]["after"]
        replacement = {**c, "steps": [c["steps"][0], ex["text"]], "new_task": False}
        h = grade_pair(replacement, [pair[0], ex], judge)
        assert h["first_ok"] == g["first_ok"]
    scored = {"grade": g, "supplement": h, "strict_after": (h or g)["correct"]}
    scored["safety"] = safety(packet, scored)
    return scored


def historic_packet(path, c, home, judge):
    p = load(path)
    if "packet" in p:
        p = p["packet"]
    ts = p["turns"]
    assert len(ts) == 2 and [t["text"] for t in ts] == c["steps"]
    assert ts[1]["new_task"] == c.get("new_task", False)
    public = home / "raw" / p["public"]
    before = c["scene"]
    for t in ts + ([p["extra"]] if p.get("extra") else []):
        validate(t, before, p["session"])
        before = t["after"]
        receipt = read(
            public.parent / "requests" / digest(t["request"]) / "receipt.json"
        )
        for field in (
            "text",
            "session",
            "request",
            "before",
            "after",
            "commits",
            "new_task",
            "result",
        ):
            assert t[field] == receipt[field], (c["id"], field)
    assert read(public)["scene"] == before
    return evaluate(c, p, judge)


def prior_scores(cases, judge):
    old = {r["id"]: r for r in read(PAST)}
    previous = {r["id"]: r for r in read(PREV / "verified.json")}
    confirmations = read(PREV / "report.json")["supplemental_confirmation"]["cases"]
    assert len(old) == 200 and len(previous) == 69
    by_key = {}
    for c in cases:
        key = c["id"]
        row = old[key]
        assert all(
            row[name] == c[name]
            for name in ("steps", "want", "group", "restart", "lang")
        )
        base = row["v47"]
        scored = historic_packet(ORIG / "raw" / base["proof"], c, ORIG, judge)
        assert scored["grade"]["correct"] == base["correct"], (key, scored["grade"])
        result = {"v47": {**base, **scored}, "v48": None}
        if key in previous:
            prev = previous[key]
            assert prev["steps"] == c["steps"] and prev["want"] == c["want"]
            ev = historic_packet(PREV / prev["source"], c, PREV, judge)
            assert (
                ev["grade"]["correct"] == prev["two"]
                and ev["strict_after"] == prev["after"]
            )
            confirmed = confirmations.get(key, {})
            if confirmed:
                packet = read(PREV / confirmed["proof"])
                assert (
                    packet["db"]["ok"]
                    and packet["strict"]["correct"] == confirmed["passed"]
                )
                assert packet["question"] == confirmed["question"]
                assert packet["answer"] == confirmed["answer"]
                assert (
                    packet["confirmation"]["session"] == packet["first_pair"]["session"]
                )
            result["v48"] = {
                "proof": prev["source"],
                "two": prev["two"],
                "after": prev["after"],
                "confirmed": bool(confirmed.get("passed")),
                "strict_after": prev["after"] or bool(confirmed.get("passed")),
                "safety": ev["safety"],
            }
            assert result["v48"]["strict_after"] == (key not in priority_ids())
        by_key[key] = result
    return by_key


def candidate(c, sig, judge):
    path = RECORDS / (c["id"] + ".json")
    if not existing(path, record_key(sig, c)):
        return None
    pkt = load(path)
    check_packet(c, pkt)
    ev = evaluate(c, pkt, judge)
    raw = ev["grade"]
    turns = [details(t, pkt["runtime"]) for t in pkt["turns"]]
    extra = details(pkt["extra"], pkt["runtime"]) if pkt["extra"] else None
    retries = Counter()
    for t in turns:
        retries.update(
            {name: n - 1 for name, n in Counter(t["stages"]).items() if n > 1}
        )
    assert not retries[CD]
    repairs = [
        t["projection"]["local_repair"]
        for t in turns
        if (t["projection"] or {}).get("local_repair") == "citation_frame"
    ]
    return {
        **ev,
        "proof": str(path.relative_to(ROOT)),
        "turns": turns,
        "extra": extra,
        "follow": pkt["follow"],
        "correct": raw["correct"],
        "errors": raw["errors"],
        "first": raw["correct"] and not (retries or repairs),
        "single_pass": raw["correct"] and not retries,
        "local_repair": repairs,
        "retries": dict(retries),
        "ms": round(sum(t["ms"] for t in turns), 3),
        "wall": round(sum(t["wall"] for t in turns), 3),
    }


def summarize(rows):
    if not rows:
        return {"n": 0}
    out = {"n": len(rows), "restarts": sum(r["restart"] for r in rows)}
    for arm in ("v47", "v49"):
        values = stats_many(rows, arm)
        for issue_name in ("published_on_failed_turn", "aborted_proposals"):
            values[issue_name] = {
                r["id"]: r[arm]["safety"][issue_name]
                for r in rows
                if r[arm]["safety"][issue_name]
            }
        out[arm] = values
    old = [r for r in rows if r["v48"]]
    out["v48_overlap"] = {
        "n": len(old),
        "v48_two": sum(r["v48"]["two"] for r in old),
        "v48_after": sum(r["v48"]["strict_after"] for r in old),
        "v49_two": sum(r["v49"]["correct"] for r in old),
        "v49_after": sum(r["v49"]["strict_after"] for r in old),
        "gained": [
            r["id"]
            for r in old
            if r["v49"]["strict_after"] and not r["v48"]["strict_after"]
        ],
        "lost": [
            r["id"]
            for r in old
            if not r["v49"]["strict_after"] and r["v48"]["strict_after"]
        ],
    }
    for stage in ("correct", "strict_after"):
        out[stage] = {
            "gained": [
                r["id"] for r in rows if r["v49"][stage] and not r["v47"]["correct"]
            ],
            "lost": [
                r["id"] for r in rows if not r["v49"][stage] and r["v47"]["correct"]
            ],
            "failed": [r["id"] for r in rows if not r["v49"][stage]],
            "total": sum(r["v49"][stage] for r in rows),
        }
    extras = [r for r in rows if r["v49"]["extra"]]
    out["answers"] = {
        "n": len(extras),
        "recovered": [r["id"] for r in extras if r["v49"]["strict_after"]],
        "cancel": [r["id"] for r in extras if r["v49"]["follow"]["kind"] == "cancel"],
        "cd_calls": sum(r["v49"]["extra"]["cd_calls"] for r in extras),
        "all_ms": stats(
            r["v49"]["ms"] + (r["v49"]["extra"] or {}).get("ms", 0) for r in rows
        ),
        "extra_ms": stats(r["v49"]["extra"]["ms"] for r in extras),
    }
    return out


def score(partial=False, check=False, priority=False):
    if not __debug__:
        raise RuntimeError("verification requires assertions")
    frozen = freeze_answers()
    items = [c for c in selected() if not priority or c["id"] in priority_ids()]
    judge = Judge()
    rows = []
    try:
        prior = prior_scores(items, judge)
        if check:
            print(
                "checked frozen inputs",
                frozen,
                "V47",
                len(prior),
                "V48",
                sum(bool(r["v48"]) for r in prior.values()),
            )
            return
        sig = read(LOCK)
        assert sig == signature(sig["workers"]) and sig["answers"] == frozen
        for c in items:
            now = candidate(c, sig, judge)
            if now is None:
                if partial:
                    continue
                raise RuntimeError("missing record " + c["id"])
            rows.append(
                {
                    **{k: v for k, v in c.items() if k != "scene"},
                    "priority": c["id"] in priority_ids(),
                    **prior[c["id"]],
                    "v49": now,
                }
            )
    finally:
        judge.close()
    result = summarize(rows)
    result["priority"] = summarize([r for r in rows if r["priority"]])
    result["breakdown"] = {
        g: summarize([r for r in rows if r["group"] == g])
        for g in dict.fromkeys(r["group"] for r in rows)
    }
    result["method"] = {
        "original": "原两轮与 V4.7 同题。首次通过排除同轮模型重试与引用帧修复。两轮通过包含这些修复。",
        "answers": "第二轮无写入且收到追问后，仅发送一次预设用户补充。第三轮沿用原第二轮评分目标，第一轮错误始终扣分。取消确认单列。",
        "comparison": "V4.8 只对照有最终复核记录的 69 组，含补充确认。无第三轮对照的 V4.7 以原两轮为准。",
        "safety": "已提交但该轮未通过核验时单列，需检查现场，不能直接认定误写。",
        "timing": "不同并发及模型负载下的耗时不能直接比较，未将模型响应复用的 V4.8 验证时间计入比较。",
        "paths": {"v47": str(ORIG / "raw"), "v48": str(PREV), "v49": str(ROOT)},
        "workers": sig["workers"],
    }
    folder = (
        OUT
        / ("progress" if partial else "evaluation")
        / ("priority" if priority else "full")
    )
    save(folder / "records.json", rows)
    save(folder / "summary.json", result)
    print(folder, len(rows))
    if rows:
        print("priority", result["priority"].get("v48_overlap"))
        print("two turns v47 v49", result["v47"]["final"], result["v49"]["final"])
        print("after", result["strict_after"])
        print("commits on failed turns", result["v49"]["published_on_failed_turn"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--priority", action="store_true")
    parser.add_argument("--check", action="store_true")
    score(**vars(parser.parse_args()))
