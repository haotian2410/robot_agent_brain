"""Pair frozen V4.7 and live V4.8 receipts. No service or policy activation."""

from __future__ import annotations

import argparse
from collections import Counter

from bench46 import existing
from cohort48 import (
    CONTROLS,
    ORIG,
    OUT,
    WRITES,
    archived,
    baseline,
    evaluate,
    freeze_answers,
    selected,
)
from paths46 import ROOT, digest, read, save
from replay48 import CD, LOCK, RECORDS, check_packet, record_key, signature, validate
from review46 import stats
from score47 import details, stats_many


def original(c, old):
    packet, g = archived(c, old)
    for i, t in enumerate(packet["turns"]):
        expected = packet["turns"][0]["after"] if i else c["scene"]
        validate(t, expected, packet["session"])
        receipt = read(
            (ORIG / "raw" / packet["public"]).parent / "requests" / digest(t["request"]) / "receipt.json"
        )
        for name in ("text", "session", "request", "before", "after", "commits", "new_task", "result"):
            assert receipt[name] == t[name], (c["id"], i, name)
    rs = old[c["id"]]
    assert rs["correct"] == g["correct"]
    for t in rs["turns"]:
        for link in t["traces"]:
            assert (ORIG / "raw" / link).is_file(), link
    ext = evaluate(c, packet["turns"])
    # Historical trials never had a user answer; do not generate counterfactuals.
    ext.pop("follow")
    return {**rs, **ext, "safety": safety(packet, ext)}


def safety(packet, ev):
    """Preserve concrete differences and rejected private proposals separately."""
    turns = packet["turns"] + ([packet["extra"]] if packet.get("extra") else [])
    oks = [ev["grade"]["first_ok"], ev["grade"]["second_ok"]]
    if ev["supplement"]:
        oks.append(ev["supplement"]["second_ok"])
    out = {"published_on_failed_turn": [], "aborted_proposals": [], "modifications": []}
    for i, (t, ok) in enumerate(zip(turns, oks, strict=True), 1):
        if t.get("aborted") and t.get("staged_writes"):
            out["aborted_proposals"].append(i)
        if not t["commits"]:
            continue
        if not ok:
            out["published_on_failed_turn"].append(i)
        old, new = ({o["object_id_in_scene"]: o for o in t[x]["objects"]} for x in ("before", "after"))
        out["modifications"].append(
            {
                "turn": i,
                "added": sorted(new.keys() - old.keys()),
                "removed": sorted(old.keys() - new.keys()),
                "changed": sorted(k for k in old.keys() & new.keys() if old[k] != new[k]),
            }
        )
    return out


def candidate(c, sig):
    path = RECORDS / (c["id"] + ".json")
    if not existing(path, record_key(sig, c)):
        return None
    pkt = read(path)["record"]
    check_packet(c, pkt)
    pair = pkt["turns"]
    ex = evaluate(c, pair, pkt["extra"])
    raw = ex["grade"]
    turns = [details(t, pkt["runtime"]) for t in pair]
    extra = details(pkt["extra"], pkt["runtime"]) if pkt["extra"] else None

    # Preserve V4.7's first-pass rule. "standalone" is a normal structural
    # compilation, while repairing a citation frame is a correction.
    retries = Counter()
    for t in turns:
        retries.update({name: n - 1 for name, n in Counter(t["stages"]).items() if n > 1})
    assert not retries[CD]
    repairs = [
        t["projection"]["local_repair"]
        for t in turns
        if (t["projection"] or {}).get("local_repair") == "citation_frame"
    ]
    return {
        **ex,
        "proof": str(path.relative_to(ROOT)),
        "turns": turns,
        "extra": extra,
        "correct": raw["correct"],
        "errors": raw["errors"],
        "first": raw["correct"] and not (retries or repairs),
        "single_pass": raw["correct"] and not retries,
        "local_repair": repairs,
        "retries": dict(retries),
        "ms": round(sum(t["ms"] for t in turns), 3),
        "wall": round(sum(t["wall"] for t in turns), 3),
        "safety": safety(pkt, ex),
    }


def summary(rows):
    if not rows:
        return {"n": 0}
    out = {"n": len(rows)}
    for arm in ("v47", "v48"):
        stats_arm = stats_many(rows, arm)
        stats_arm["target_before"] = sum(r[arm]["target_before"] for r in rows)
        stats_arm["first_turn_ok"] = sum(r[arm]["grade"]["first_ok"] for r in rows)
        stats_arm["second_turn_ok"] = sum(r[arm]["grade"]["second_ok"] for r in rows)
        for issue in ("published_on_failed_turn", "aborted_proposals"):
            stats_arm[issue] = {r["id"]: r[arm]["safety"][issue] for r in rows if r[arm]["safety"][issue]}
        out[arm] = stats_arm
    out["gained"] = [r["id"] for r in rows if r["v48"]["correct"] and not r["v47"]["correct"]]
    out["lost"] = [r["id"] for r in rows if not r["v48"]["correct"] and r["v47"]["correct"]]
    extra = [r for r in rows if r["v48"]["extra"]]
    out["after_user_answer"] = {
        "n": len(extra),
        "ids": [r["id"] for r in extra],
        "strict_recovered": [r["id"] for r in extra if r["v48"]["strict_after"]],
        "target_recovered": [r["id"] for r in extra if r["v48"]["target_after"]],
        "strict_total": sum(r["v48"]["strict_after"] for r in rows),
        "target_total": sum(r["v48"]["target_after"] for r in rows),
        "target_without_strict": [
            r["id"] for r in rows if r["v48"]["target_after"] and not r["v48"]["strict_after"]
        ],
        "strict_failed": [r["id"] for r in rows if not r["v48"]["strict_after"]],
        "extra_ms": stats(r["v48"]["extra"]["ms"] for r in extra),
        "extra_cd_calls": sum(r["v48"]["extra"]["cd_calls"] for r in extra),
        "all_turns_ms": stats(r["v48"]["ms"] + (r["v48"]["extra"] or {}).get("ms", 0) for r in rows),
    }
    edits = [r for r in rows if r["want"][1]["op"] in WRITES]
    out["second_edit"] = {
        "n": len(edits),
        "v47": sum(r["v47"]["target_before"] for r in edits),
        "v48": sum(r["v48"]["target_before"] for r in edits),
        "v48_after": sum(r["v48"]["target_after"] for r in edits),
    }
    return out


def score(partial=False, check=False):
    if not __debug__:
        raise RuntimeError("verification requires assertions")
    frozen = freeze_answers()
    items = selected()
    old = baseline()
    if check:
        outputs = [original(c, old) for c in items]
        print(
            "offline validation:",
            len(items),
            "pairs,",
            sum(r["correct"] for r in outputs),
            "controls,",
            frozen,
        )
        return
    sig = read(LOCK)
    assert sig == signature(sig["workers"]) and sig["answers"] == frozen
    rows = []
    for c in items:
        now = candidate(c, sig)
        if now is None:
            if partial:
                continue
            raise RuntimeError("missing record " + c["id"])
        prior = original(c, old)
        rows.append(
            {
                **{k: v for k, v in c.items() if k != "scene"},
                "set": "controls" if c["id"] in CONTROLS else "previous_failures",
                "v47": prior,
                "v48": now,
            }
        )
    result = summary(rows)
    for key in ("previous_failures", "controls"):
        result[key] = summary([r for r in rows if r["set"] == key])
    result["breakdown"] = {
        group: summary([r for r in rows if r["group"] == group])
        for group in dict.fromkeys(r["group"] for r in rows)
    }
    result["method"] = {
        "cohort": "59 组原失败与 10 组原通过样本，非随机抽样，不能外推到全量。",
        "original": "沿用 extension47.grade 的两轮严格判分，不引入第三轮结果。旧版不重跑。",
        "after_user_answer": "仅在第二轮主动询问、前两轮无误写、且预期编辑时补充一次，保留首轮判定。",
        "target": "若第一轮预期不修改且确实未写入，允许首轮诊断不合规，仅计第二轮目标是否达成。首轮应编辑则必须严格通过。",
        "published_on_failed_turn": "存在提交且该轮评分未过，需核对具体对象与回执，不能直接等同误写。",
        "paths": {"v47": str(ORIG / "raw"), "v48": str(ROOT)},
        "workers": sig["workers"],
    }
    d = OUT / ("progress" if partial else "evaluation") / "full"
    save(d / "records.json", rows)
    save(d / "summary.json", result)
    used = [
        {
            "id": r["id"],
            **r["v48"]["follow"],
            "strict": r["v48"]["strict_after"],
            "target": r["v48"]["target_after"],
            "errors": r["v48"]["supplement"]["errors"],
        }
        for r in rows
        if r["v48"]["extra"]
    ]
    save(d / "answers_used.json", used)
    print(len(rows), "pairs,", len(used), "third turns")
    for k in ("previous_failures", "controls"):
        b = result[k]
        if b["n"]:
            print(
                k,
                b["n"],
                "strict",
                b["v47"]["final"],
                b["v48"]["final"],
                "after",
                b["after_user_answer"]["strict_total"],
                "target",
                b["after_user_answer"]["target_total"],
            )
    print(d)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--partial", action="store_true")
    parser.add_argument(
        "--check", action="store_true", help="Verify only the original receipts, no services."
    )
    score(**vars(parser.parse_args()))
