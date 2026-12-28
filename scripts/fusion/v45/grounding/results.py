"""Aggregate a matched, non-actuating R2/R3 comparison. Never reuse image labels in planning."""

from __future__ import annotations

from collections import Counter, defaultdict
from functools import cache, lru_cache
from pathlib import Path

import numpy as np
from shared45 import MODES, digest, quant, read, save

from grounding.replay import CATEGORIES, ROOT, STAGES, data
from grounding.workspace import PREVIOUS

COMPARISON = ROOT / "comparison"
BRANCHES = ("round2", "final")
PAPER = ("eval", "sim", "real", "blind", "external")
NAMES = {"sim_truth": "纯仿真", "sim_vision": "仿真真实", "real": "真机照片"}
STAGE_NAMES = {
    "round2": "上一版",
    "role_check": "统一动作判断",
    "combined": "合并分差证据",
    "terms": "规范物名与修饰",
    "aligned": "局部校框",
    "final": "本轮",
}
SETS = {
    "old": "原普通抓放",
    "sim": "新增仿真场景",
    "real": "首批新实拍",
    "blind": "独立盲测一",
    "external": "独立盲测二",
    "held": "两批独立盲测",
    "all_real": "全部新实拍",
    "other": "原抓起与开关",
    "special": "原特殊放置",
    "all_old": "原全部任务",
}
SHORT = ("old", "sim", "real", "blind", "external", "held", "all_real")
FLAT = ("old", "sim", "real", "blind", "external", "special", "other")
TASKS = ("PickUp", "Open", "Close")


def key(r):
    return (r["split"], r["mode"], r["id"])


def groups(k):
    return (
        [("eval", k)]
        if k in {"old", "other", "special", "all_old"}
        else [
            (s, k)
            for s in {
                "held": ("blind", "external"),
                "all_real": ("real", "blind", "external"),
            }.get(k, (k,))
        ]
    )


def include(r, k):
    cat = r["category"]
    if k == "old":
        return cat in CATEGORIES
    if k == "other":
        return cat in TASKS
    if k == "special":
        return cat not in TASKS and cat not in CATEGORIES
    return True


@cache
def records(stage, sp):
    return read(ROOT / "replay" / stage / (sp + ".json"))


@cache
def cases(sp):
    return {c["id"]: c for c in data(sp)}


def subset(stage, k, m):
    return [
        r
        for sp, _ in groups(k)
        for r in records(stage, sp)
        if r["mode"] == m and include(r, k)
    ]


def valid_keys(which=SETS):
    for k in which:
        for m in MODES:
            if (k in ("sim",) and m == "real") or (
                k in ("real", "blind", "external", "held", "all_real") and m != "real"
            ):
                continue
            yield k, m


def correct(r):
    return r["accepted"] and r["correct"]


def rate(n, d):
    return round(n / d, 6) if d else None


def counts(rs):
    n = len(rs)
    a = sum(r["accepted"] for r in rs)
    ok = sum(correct(r) for r in rs)
    return {
        "n": n,
        "accepted": a,
        "correct": ok,
        "errors": a - ok,
        "abstained": n - a,
        "success": rate(ok, n),
        "precision": rate(ok, a),
    }


@lru_cache(maxsize=1)
def measurements():
    field = {}
    clock = defaultdict(list)
    frames = {}
    varying = []
    for tag in ("", "-extra"):
        for row in read(COMPARISON / f"field{tag}.json"):
            ident = (row["stage"], *key(row))
            assert (
                ident not in field and not row["executed"] and not row["dispatchable"]
            )
            field[ident] = row
        varying.extend(read(COMPARISON / f"stability{tag}.json"))
        root = ROOT / "performance"
        if tag:
            root /= "external"
        for x in read(root / "frames.json"):
            frames[x["oid"]] = x
        for rep in range(4):
            for row in read(root / f"interleaved-{rep}.json"):
                ident = (row["stage"], *key(row))
                assert (
                    row["rep"] == len(clock[ident])
                    and not row["executed"]
                    and not row["dispatchable"]
                )
                clock[ident].append(row)
    assert all(len(rows) == 4 for rows in clock.values())
    return (
        field,
        clock,
        frames,
        varying,
        read(COMPARISON / "preview.json") | read(COMPARISON / "preview-extra.json"),
    )


def latency(r):
    f, c, _, _, points = measurements()
    k = (r["stage"], *key(r))
    return f.get(k, {}), c.get(k, []), points.get("/".join(k))


def trigger(r):
    return r.get("trace", {}).get("local") or {}


def reason(r):
    if correct(r):
        return "ok"
    if r["accepted"]:
        return "mismatch:" + ",".join(r.get("diff", []))
    if r["status"] == "gate":
        g = r["gate"]
        if g.get("guard"):
            return str(g["guard"])
        if g["raw_task"] != "PickAndPlace":
            return "task_label"
        if r["mode"] == "sim_truth" and g.get("domain") != "robot_task":
            return "domain_label"
        return "margin"
    return r.get("error", "fallback")


def timing(rs):
    fs, clocks, frames, _, _ = measurements()
    keys = [(r["stage"], *key(r)) for r in rs]
    field = [fs[k] for k in keys]
    valid = [x for x in field if x["ms"] is not None]
    pairs = [clocks[k] for k in keys if k in clocks]
    assert len(pairs) == len(valid)
    first = [arr[0] for arr in pairs]
    cached = [r for arr in pairs for r in arr[1:]]
    unique = {r["obs_id"] for r in rs if r.get("obs_id") in frames}

    def timer(sub, field="wall_ms"):
        return quant([p[field] for p in sub])

    local = [x for x in first if x["local"].get("called")]
    triggered = [x for x in first if x["local"]]
    hit = [x for x in field if x.get("local", {}) and x["local"].get("called")]
    different = [x["id"] for x in first if not x["same"]]
    assert not any(not x["same"] for x in cached)
    missing = {
        cases(r["split"])[r["id"]]["modes"][r["mode"]]["image_sha256"]
        for r in rs
        if r.get("error") == "missing_frame"
    }
    rejected = [
        read(ROOT / "photos" / h / "unusable.json")["latency_ms"] for h in missing
    ]
    return {
        "first": timer(first),
        "same_frame": timer(cached),
        "actual_calls": len(local),
        "local_requested": len(triggered),
        "inference_ms": quant([x["local"]["inference_ms"] for x in local]),
        "direct": timer([x for x in first if not x["local"].get("called")]),
        "fresh_vs_frozen_changes": different,
        "embedding_ms": timer(cached, "embedding_ms"),
        "head_ms": timer(cached, "head_ms"),
        "parse_ms": timer(cached, "parse_ms"),
        "compile_ms": timer(cached, "compile_ms"),
        "global": quant([frames[i]["global_ms"] for i in unique] + rejected),
        "registration": quant([frames[i]["registration_ms"] for i in unique])
        if rs[0]["stage"] == "final"
        else {"n": 0},
        "updated_boxes": sum(frames[i]["count"] for i in unique)
        if rs[0]["stage"] == "final"
        else 0,
        "preview": {
            **counts(field),
            "not_timed": len(field) - len(valid),
            "wall": timer(valid, "ms"),
            "called_roi": len(hit),
            "no_extra": timer(
                [
                    x
                    for x in valid
                    if not x["point_ms"] and not (x["local"] or {}).get("called")
                ],
                "ms",
            ),
            "same_point_free": timer([x for x in valid if x["point_ms"] is None], "ms"),
            "successful": timer([x for x in valid if correct(x)], "ms"),
            "point_ms": quant(
                [p["point_ms"] for p in field if p["point_ms"] is not None]
            ),
            "errors_by_id": [
                r["id"] for r in field if r["accepted"] and not r["correct"]
            ],
            "declines": dict(Counter(r["reason"] for r in field if not r["accepted"])),
        },
    }


def pair(a, b):
    assert [(key(x), x["text"]) for x in a] == [(key(x), x["text"]) for x in b]
    changes = defaultdict(list)
    perf = defaultdict(list)
    for x, y in zip(a, b, strict=True):
        changes[int(correct(y)) - int(correct(x))].append(x["id"])
        p = cases(x["split"])[x["id"]]["modes"][x["mode"]]
        perf[p.get("image_sha256") or digest(Path(p["image"]).read_bytes())].append(
            int(correct(y)) - int(correct(x))
        )
    ret = {"gains": changes[1], "lost": changes[-1], "n_photos": len(perf)}
    if len(perf) > 1:
        # Same image, multiple instructions. Each bootstrap cluster contains all
        # of the paired outcomes on that image, never the two sides independently.
        a1 = np.array([sum(xs) for xs in perf.values()])
        b1 = np.array([len(xs) for xs in perf.values()])
        boot = np.random.default_rng(93).integers(len(perf), size=(10000, len(perf)))
        ret["paired_image_delta_95pp"] = [
            round(float(n), 2)
            for n in np.percentile(100 * a1[boot].sum(1) / b1[boot].sum(1), [2.5, 97.5])
        ]
    return ret


def inspect(k, m):
    tables = {stage: subset(stage, k, m) for stage in STAGES}
    previous, candidate = [tables[s] for s in BRANCHES]
    assert all(len(rows) == len(previous) for rows in tables.values())
    comparison = pair(previous, candidate)
    comparison["ablation"] = {k: counts(v) for k, v in tables.items()}
    for stage in BRANCHES:
        group = tables[stage]
        result = counts(group)
        result["reasons"] = dict(Counter(reason(r) for r in group if not correct(r)))
        result["offered"] = sum(r["gate"]["authorized"] != "standard" for r in group)
        result["local_checks"] = sum(bool(trigger(r)) for r in group)
        result["unique_verified"] = len(
            {trigger(r)["key"] for r in group if "inference_ms" in trigger(r)}
        )
        result["missing"] = sum(r["status"] == "missing" for r in group)
        result["local_correct"] = sum(bool(trigger(r)) and correct(r) for r in group)
        if k in SHORT:
            result["timing"] = timing(group)
            preview = 0
            for r in group:
                _, _, point = latency(r)
                if r.get("preview", {}).get("requires_point"):
                    if not point:
                        raise ValueError("unverified_point " + str(key(r)))
                    if not point["valid"]:
                        continue
                preview += correct(r)
            result["frozen_point_success"] = preview
        comparison[stage] = result
    if k in SHORT:
        field = measurements()[0]
        comparison["preview_pair"] = pair(
            *[[field[(st, *key(r))] for r in tables[st]] for st in BRANCHES]
        )
    return comparison


def test_negatives():
    result = {}
    fields = measurements()[0].values()
    for sp in ("negative", "challenge", "holdout", "absence"):
        result[sp] = {}
        for m in MODES:
            terms = [r for r in records("final", sp) if r["mode"] == m]
            if not terms:
                continue
            focus = {}
            for st in BRANCHES:
                rs = [r for r in records(st, sp) if r["mode"] == m]
                neg = [
                    r
                    for r in rs
                    if sp in ("negative", "absence") or r["expected"] is None
                ]
                row = {
                    "tested": len(neg),
                    "wrong_admit": [r["id"] for r in neg if r["accepted"]],
                    "positive_control": counts([r for r in rs if r not in neg]),
                    "no_frame": sum(r["status"] == "missing" for r in neg),
                }
                if sp == "absence":
                    p = [
                        r
                        for r in fields
                        if r["split"] == sp and r["mode"] == m and r["stage"] == st
                    ]
                    assert len(p) == len(neg)
                    row.update(
                        preview_wrong=[r["id"] for r in p if r["accepted"]],
                        calls=sum(
                            bool(r.get("local") and r["local"].get("called")) for r in p
                        ),
                    )
                focus[st] = row
            result[sp][m] = focus
    return result


def summary():
    all_stats = {f"{k}/{m}": inspect(k, m) for k, m in valid_keys()}
    field, clock, frames, varying, point = measurements()
    usable = [
        r for r in varying if all(t["inference_ms"] is not None for t in r["trials"])
    ]
    first = records("final", "eval")
    previous = records("round2", "eval")
    by_source = {}
    for st in BRANCHES:
        items = defaultdict(list)
        for sp in ("real", "blind", "external"):
            for r in records(st, sp):
                x = cases(sp)[r["id"]]["modes"]["real"]
                items[x["photo"][0]].append(r)
        by_source[st] = {name: counts(rows) for name, rows in items.items()}
    deltas = []
    for row in first:
        if row["category"] not in CATEGORIES:
            continue
        f = field[("final", *key(row))]
        _, _, p = latency(row)
        preview_hit = correct(row) and (not p or p["valid"])
        if preview_hit != correct(f):
            info = {
                "id": row["id"],
                "mode": row["mode"],
                "reason": f["reason"] or "became_valid",
                "from": preview_hit,
                "to": correct(f),
            }
            if trigger(row) and f.get("local") and "inference_ms" in f["local"]:
                a = ROOT / "proof/local" / trigger(row)["key"]
                b = Path(f["proof"]).parents[1] / "roi" / f["local"]["key"]
                info["input_equal"] = (
                    read(a / "query.json")["request_sha"]
                    == read(b / "query.json")["request_sha"]
                )
                info["first_response"] = read(a / "verified.json")["result"]
                info["live_response"] = read(b / "verified.json")["result"]
            deltas.append(info)
    assert len(first) == len(previous) == 450
    for h in ("eval", "holdout", "negative"):
        from grounding.replay import check_reference

        check_reference(h, records("round2", h))
    report = {
        "version": "V4.5 · 隔离实验第三轮",
        "scope": {
            "actuation": False,
            "baseline": str(PREVIOUS),
            "output": str(ROOT),
            "n_frozen": sum(len(records("final", x)) for x in PAPER),
            "timed": sum(len(xs) for xs in clock.values()),
            "n_previews_including_absent": len(field),
            "camera_observations_timed": len(frames),
            "extra_point_proposals": len(point),
        },
        "comparisons": all_stats,
        "negative": test_negatives(),
        "sources": by_source,
        "stability": {
            "requests": len(varying),
            "actual": len(usable),
            "varied": [key(r) for r in usable if not r["consistent"]],
            "changes_live": deltas,
        },
    }
    save(ROOT / "report.json", report)
    return report


if __name__ == "__main__":
    s = summary()
    print(s["scope"])
    for entry, g in s["comparisons"].items():
        print(
            entry,
            *(str(g[st]["correct"]) + "/" + str(g[st]["accepted"]) for st in BRANCHES),
            g.get("paired_image_delta_95pp"),
        )
