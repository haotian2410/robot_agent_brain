"""Receipt-first grading. Do not reuse repeated attempts as corrections."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from assess_r3 import examine_movement
from extension47 import grade
from judge46 import Judge, load, objmap
from paths46 import ROOT, digest, read, save
from replay47 import ARMS, OUT, cases, folder
from review46 import issue, memory, stats

CD = "context_decomposition"


def grade_record(c, ts, old, judge):
    key = c["id"]
    if key.startswith("M"):
        return old[key]["errors"]
    if key.startswith("U"):
        start, end = ts
        w = c["want"]
        _, errs = examine_movement(judge, start, w["first"])
        errs.extend(
            judge.compare(end["before"], end["after"], w["second"], end)["errors"]
        )
        if end["route"]["lane"] in ("robot", "edit"):
            errs.append("context_bypass")
        return errs
    return grade(c, ts)["errors"]


def details(t, runtime):
    res = t["result"]
    metrics = res.get("metrics", {})
    calls = metrics.get("model_call_details", [])
    rt = t["route"]
    cd = [m for m in calls if m["stage"] == CD]
    decision = metrics.get(CD, {}).get("decision", {})
    assert t["dup_ok"] and not res.get("executed") and t["commits"] in (0, 1)
    assert t["commits"] or t["before"] == t["after"]
    assert [m["stage"] for m in calls] == t["model_calls"]
    old, new = objmap(t["before"]), objmap(t["after"])
    ids = sorted(i for i in old.keys() | new.keys() if old.get(i) != new.get(i))
    stages = [a for a in calls if a["stage"] != "decision_router"]
    paths = [
        str(Path(runtime) / "traces" / a["stage"] / (a["request_id"] + ".json"))
        for a in stages
    ]
    for f in paths:
        assert (ROOT / f).is_file(), f
    # Within this corpus each user turn requests one action. A repeated
    # generative stage is a retry even if the wrapper drops its retry flag.
    return {
        "lane": rt.get("lane"),
        "status": issue(t),
        "reply": res.get("reply"),
        "ids": ids,
        "commits": t["commits"],
        "aborted": t.get("aborted", False),
        "decision": decision,
        "projection": rt.get("context47"),
        "traces": paths,
        "stages": [a["stage"] for a in stages],
        "attempts": [a["status"] for a in stages],
        "cd_calls": len(cd),
        "cd_ms": round(sum(m["elapsed_seconds"] * 1000 for m in cd), 3),
        "cd_tokens": sum(m.get("prompt_tokens", 0) for m in cd),
        "u_ms": round(
            sum(
                m["elapsed_seconds"] * 1000
                for m in stages
                if m["stage"] == "task_understanding"
            ),
            3,
        ),
        "ms": t["ms"],
        "wall": t["receipt_ms"],
    }


def decode_arm(phase, trial, arm, group, judge):
    d = folder(phase, trial, arm)
    archived = {r["id"]: r for r in memory(str(d.relative_to(ROOT)), partial=True)}
    out = {}
    for c in group:
        key = c["id"]
        path = d / "records" / (key + ".json")
        if not path.exists():
            continue
        pack = load(path)
        turns = pack["turns"]
        assert len(turns) == 2 and turns[0]["before"] == c["scene"]
        assert turns[0]["after"] == turns[1]["before"]
        assert turns[-1]["after"] == read(ROOT / pack["public"])["scene"]
        assert all(
            t["session"] == pack["session"] and t["text"] == q
            for t, q in zip(turns, c["steps"])
        )
        errors = grade_record(c, turns, archived, judge)
        t = [details(e, pack["runtime"]) for e in turns]
        retries = Counter()
        for a in t:
            for name, n in Counter(a["stages"]).items():
                if n > 1:
                    retries[name] += n - 1
        if arm == "v47":
            assert not retries[CD]
        repaired = [
            a["projection"]["local_repair"]
            for a in t
            if (a.get("projection") or {}).get("local_repair") == "citation_frame"
        ]
        out[key] = {
            "correct": not errors,
            "first": not errors and not retries and not repaired,
            "single_pass": not errors and not retries,
            "local_repair": repaired,
            "retries": dict(retries),
            "errors": errors,
            "proof": str(path.relative_to(ROOT)),
            "turns": t,
            "ms": round(sum(x["ms"] for x in t), 3),
            "wall": round(sum(x["wall"] for x in t), 3),
        }
    return out


def stats_many(rows, arm):
    xs = [r[arm] for r in rows]
    turns = [t for x in xs for t in x["turns"]]
    n = len(xs)
    return {
        "n": n,
        "first": sum(x["first"] for x in xs),
        "final": sum(x["correct"] for x in xs),
        "recovered": sum(x["correct"] and not x["first"] for x in xs),
        "single_pass": sum(x["single_pass"] for x in xs),
        "local_repair": sum(bool(x["local_repair"]) for x in xs),
        "retries": dict(sum((Counter(x["retries"]) for x in xs), Counter())),
        "retry_groups": sum(bool(x["retries"]) for x in xs),
        "failed": [r["id"] for r in rows if not r[arm]["correct"]],
        "pair_ms": stats(x["ms"] for x in xs),
        "wall": stats(x["wall"] for x in xs),
        "turn_ms": stats(t["ms"] for t in turns),
        "follow_ms": stats(x["turns"][1]["ms"] for x in xs),
        "cd_turns": sum(bool(t["cd_calls"]) for t in turns),
        "cd_calls": sum(t["cd_calls"] for t in turns),
        "cd_max": max((t["cd_calls"] for t in turns), default=0),
        "cd_ms": stats(t["cd_ms"] for t in turns if t["cd_calls"]),
        "cd_tokens": stats(t["cd_tokens"] for t in turns if t["cd_calls"]),
        "u_ms": stats(t["u_ms"] for t in turns if t["u_ms"]),
        "lanes": dict(Counter(t["lane"] for t in turns)),
        "commits": sum(t["commits"] for t in turns),
        "idempotent_verified": len(turns),
        "aborts": sum(t["aborted"] for t in turns),
    }


def paired(rows):
    same = [r for r in rows if r["r3"]["correct"] and r["v47"]["correct"]]
    return dict(
        n=len(rows),
        **{a: stats_many(rows, a) for a in ARMS},
        both_ok=len(same),
        same_success_ms={a: stats(r[a]["ms"] for r in same) for a in ARMS},
        gained=[
            r["id"] for r in rows if not r["r3"]["correct"] and r["v47"]["correct"]
        ],
        lost=[r["id"] for r in rows if r["r3"]["correct"] and not r["v47"]["correct"]],
    )


def score(which, partial=False):
    judge = Judge()
    group = cases(which == "full")
    sig = read(OUT / "audit" / (which + ".json"))
    assert sig["inputs"] == digest(group)
    assert sig["policy"] == digest(Path(__file__).with_name("policy47.py").read_bytes())
    combined = []
    try:
        for trial in range(1, 6 if which == "six" else 2):
            table = {a: decode_arm(which, trial, a, group, judge) for a in ARMS}
            for c in group:
                k = c["id"]
                if not all(k in table[a] for a in ARMS):
                    if partial:
                        continue
                    raise RuntimeError("incomplete " + k)
                combined.append(
                    {
                        **{
                            q: c[q]
                            for q in ("id", "group", "lang", "restart", "steps", "want")
                        },
                        "trial": trial,
                        "new_task": c.get("new_task", False),
                        **{a: table[a][k] for a in ARMS},
                    }
                )
    finally:
        judge.close()
    f = OUT / ("progress" if partial else "evaluation") / which
    save(f / "records.json", combined)
    summary = paired(combined)
    for prefix in ("M", "U", "V"):
        rows = [r for r in combined if r["id"].startswith(prefix)]
        if rows:
            summary[prefix] = paired(rows)
    dimension = "id" if which == "six" else "group"
    summary["breakdown"] = {
        k: paired([r for r in combined if r[dimension] == k])
        for k in dict.fromkeys(r[dimension] for r in combined)
    }
    save(f / "summary.json", summary)
    for a in ARMS:
        b = summary[a]
        print(
            a,
            b["n"],
            b["first"],
            b["final"],
            b["retries"],
            b["pair_ms"],
            b["failed"][:40],
        )
    print("gained", summary["gained"], "lost", summary["lost"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("which", choices=["full", "six"])
    p.add_argument("--partial", action="store_true")
    score(**vars(p.parse_args()))
