"""Join measured receipts, route logs and independent checks. Reporting only."""

from __future__ import annotations

from collections import Counter
import sys
from xml.etree.ElementTree import parse

from assess_r3 import summarize_rows
from lock_r3 import checked, R3
from locked_r2 import R2
from paths46 import ROOT, read, save
from score_pairs import APPROACHES
from judge46 import load
from review46 import stats, reads
from trace_audit import evidence
from pool_results import read_pair

STORE = R3 / "audit"
SUITES = (
    "history",
    "probes",
    "robot",
    "edits",
    "supplement",
    "fresh",
    "ols",
    "continuation",
    "memory",
    "contrast",
    "spoken",
    "transitions",
    "cautions",
)
LIVE = (
    "edits",
    "supplement",
    "fresh",
    "ols",
    "continuation",
    "memory",
    "contrast",
    "spoken",
    "transitions",
    "cautions",
)
OTHER = {"guards", "move_robot"}


def compare(data):
    if not data:
        return {}
    out = summarize_rows(data)
    out["new_hits"] = [r["id"] for r in data if not r["old"]["hit"] and r["new"]["hit"]]
    out["lost_hits"] = [
        r["id"] for r in data if r["old"]["hit"] and not r["new"]["hit"]
    ]
    out["gain_pairs"] = {}
    for name, subset in (
        ("shared", [r for r in data if r["old"]["hit"] and r["new"]["hit"]]),
        ("gained", [r for r in data if not r["old"]["hit"] and r["new"]["hit"]]),
    ):
        out["gain_pairs"][name] = {
            k: stats(r[k].get("ms") for r in subset) for k in APPROACHES
        }
    for tag in APPROACHES:
        q = out[tag]
        q["published"] = sum(bool(r[tag].get("published")) for r in data)
        q["miss_ids"] = [r["id"] for r in data if not r[tag]["hit"]]
        q["final_miss_ids"] = [r["id"] for r in data if not r[tag].get("correct")]
        q["editor"] = stats(r[tag].get("editor_ms") for r in data if r[tag]["fast"])
        q["fallback"] = stats(
            r[tag]["ms"] for r in data if r[tag].get("lane") == "full"
        )
        q["route"] = Counter(r[tag].get("lane") for r in data)
        q["blocked"] = Counter(
            r[tag].get("evidence_block") for r in data if r[tag].get("evidence_block")
        )
        q["wrong_fast_ids"] = [
            r["id"] for r in data if r[tag]["fast"] and not r[tag]["hit"]
        ]
    return out


def receipts(group):
    result = read(STORE / f"receipts-{group}.json")
    for tag, item in result.items():
        assert not item["issues"]
        counts = item["counts"]
        assert counts["duplicate_checks"] == counts["turns"] and not counts.get(
            "executed"
        )
    return result


def transactions(sets, draft):
    suites = [s for s in LIVE if s in sets]
    all_tx = {s: receipts(s) for s in suites}
    combined = {}
    all_ids = set()
    all_requests = set()
    for tag in APPROACHES:
        tally = Counter()
        for s, versions in all_tx.items():
            tally.update(versions[tag]["counts"])
        events = []
        for s in suites:
            for p in sorted((R2 / tag / s / "records").glob("*.json")):
                pack = load(p)
                for i, ev in enumerate(pack["turns"]):
                    assert ev["request"] not in all_requests
                    all_requests.add(ev["request"])
                    for tx in ev["result"].get("commitReceipts", []):
                        assert tx["transactionID"] not in all_ids
                        all_ids.add(tx["transactionID"])
                    e = evidence(tag, ev)
                    if ev["route"]["lane"] in ("edit", "robot"):
                        assert not e
                    assert not ev["result"].get("executed")
                    first = ev["route"].get("gate") or {}
                    events.append(
                        dict(
                            group=s,
                            case=ev["id"],
                            turn=i + 1,
                            proof=str(p.relative_to(ROOT)),
                            text=ev["text"],
                            route=ev["route"]["lane"],
                            direct_op=ev["route"].get("operation"),
                            released=ev["commits"],
                            result=ev["result"].get("outcome"),
                            aborted=ev["aborted"],
                            block=ev["route"].get("blocked_by_evidence"),
                            answered=ev["result"].get("reply"),
                            all_ms=ev["ms"],
                            receipt_ms=ev["receipt_ms"],
                            calls=len(reads(ev)),
                            embedding=first.get("embedding_calls", 0),
                            decision=first.get("edit_top"),
                            reason=ev["route"].get("reason"),
                            qwen=[
                                {
                                    k: v
                                    for k, v in c.items()
                                    if k not in ("response", "ops")
                                }
                                for c in e
                            ],
                        )
                    )
        assert len(events) == tally["turns"]
        if not draft:
            assert len(events) == 939, tally
        tally["generation_calls"] = sum(r["calls"] for r in events)
        tally["embeddings"] = sum(r["embedding"] for r in events)
        tally["fast_generation_calls"] = sum(
            r["calls"] for r in events if r["route"] in ("edit", "robot")
        )
        tally["guard_rejections"] = sum(bool(r["block"]) for r in events)
        tally["discarded_writes"] = sum(
            len(x[tag]["protected"]) for x in all_tx.values()
        )
        combined[tag] = dict(tally)
        save(STORE / ("events-" + tag + (".draft" if draft else "") + ".json"), events)
    return {
        "totals": combined,
        "by_group": all_tx,
        "transaction_ids": len(all_ids),
        "requests": len(all_requests),
    }


def sets_for_summary(suites):
    out = {}
    for suite, data in suites.items():
        if suite == "memory":
            continue
        active = [x for x in data if x.get("eligible", True)]
        if suite == "fresh":
            active = [x for x in active if x["group"] not in OTHER]
            out["fresh_regular"] = [
                x
                for x in active
                if x["group"]
                in ("absolute", "relative", "initial_state", "color", "remove")
            ]
            out["fresh_move"] = [
                x for x in active if x["group"] in ("move_absolute", "move_relative")
            ]
            out["fresh_point"] = [
                x
                for x in active
                if x["group"] in ("absolute_metric", "relative_metric")
            ]
            out["fresh_robot"] = [x for x in data if x["group"] == "move_robot"]
            out["fresh_guards"] = [x for x in data if x["group"] == "guards"]
        if suite == "spoken":
            for kind in ("move", "add", "remove", "update_properties"):
                out["spoken_" + kind] = [
                    x for x in data if x["want"]["operation"] == kind
                ]
            for lang in ("en", "zh"):
                out["spoken_" + lang] = [x for x in data if x["lang"] == lang]
        if suite == "history":
            out["history_move"] = [x for x in data if x["group"] == "move"]
        if suite == "probes":
            out["probe_move"] = [x for x in data if x["group"] in ("move", "shift")]
        if suite == "continuation":
            out["history_policy"] = [x for x in data if x["criterion"] == "permission"]
            out["history_ask"] = [x for x in data if x["criterion"] == "ask"]
        out[suite] = active
        for group in sorted({x["group"] for x in data}):
            out[suite + "." + group] = [x for x in active if x["group"] == group]
    if all(s in suites for s in ("edits", "supplement", "fresh", "spoken")):
        out["previous"] = out["edits"] + out["fresh"] + out["supplement"]
        assert len(out["previous"]) == 480
        out["one_step"] = out["previous"] + out["spoken"]
        out["all_moves"] = out["fresh_move"] + out["spoken_move"]
        out["legacy_simple"] = out["edits"] + out["fresh_regular"] + out["supplement"]
        out["without_move"] = [
            r for r in out["one_step"] if r["want"]["operation"] != "move"
        ]
        assert len(out["without_move"]) == 510
        assert len(out["one_step"]) == 600 and len(out["all_moves"]) == 90
    return out


def summary_memory(rows):
    out = {}
    for tag in APPROACHES:
        out[tag] = dict(
            n=len(rows),
            correct=sum(x[tag]["correct"] for x in rows),
            errors=[x["id"] for x in rows if not x[tag]["correct"]],
            total=stats(sum(x[tag]["times"]) for x in rows),
            followup=stats(x[tag]["times"][-1] for x in rows),
            restart=sum(x["restart"] for x in rows),
            accuracy_by_group={
                g: dict(n=len(rr), ok=sum(r[tag]["correct"] for r in rr))
                for g in sorted({r["group"] for r in rows})
                if (rr := [r for r in rows if r["group"] == g])
            },
        )
    return out


def robot_consistency(data):
    robot = [x for x in data["robot"] if x["eligible"]]
    true = [x for x in robot if x["has_preview"]]
    assert len(robot) == 146 and all(
        x["same_assessment"] and x["scores_equal"] and x["preview_equal"] for x in robot
    )
    s = dict(
        total=150,
        valid=len(robot),
        exempt=[x["id"] for x in data["robot"] if not x["eligible"]],
        equal_decisions=len(robot),
        equal_previews=len(true),
        excluded_assessment=[
            (x["id"], x["text"], x["old"]["lane"], x["new"]["lane"])
            for x in data["robot"]
            if not x["eligible"]
        ],
    )
    scans = list(read_pair("history"))
    s["archived"] = sum(x["lane"] == "robot" for x, y in scans)
    s["archived_diffs"] = [
        x["id"]
        for x, y in scans
        if (x["lane"] == "robot") != (y["lane"] == "robot") or x["plan"] != y["plan"]
    ]
    assert not s["archived_diffs"]
    return s


def pack(draft=False):
    stamp = checked()
    current = {}
    for suite in SUITES:
        path = STORE / (suite + ".json")
        if path.is_file():
            current[suite] = read(path)
        elif not draft:
            raise FileNotFoundError(path)
    cohorts = sets_for_summary(current)
    table = {k: compare(rows) for k, rows in cohorts.items() if rows}
    facts = {}
    for path in sorted(STORE.glob("factor-*.json")):
        factors = read(path)
        facts[path.stem[7:]] = {k: factors[k] for k in ("totals", "profile")}
    summary = dict(
        status="partial" if draft else "final",
        assay="V4.6 R2 vs R3",
        lock=stamp,
        old_config=read(R2 / "training/edit.json"),
        new_config=read(R3 / "training/edit.json"),
        samples={s: len(c) for s, c in current.items()},
        measures=table,
        attribution=facts,
        robot=robot_consistency(current),
        transactions=transactions(current, draft),
        environment=read(R3 / "environment.json"),
    )
    if "memory" in current:
        summary["memory"] = summary_memory(current["memory"])
    if (STORE / "repeat.json").is_file():
        summary["timing"] = read(STORE / "repeat.json")
    suite_results = {}
    for f in ("isolated", "revision", "r3", "related"):
        xml = ROOT / "regression" / (f + ".xml")
        if xml.exists():
            t = parse(xml).getroot().find("testsuite")
            suite_results[f] = {
                k: int(t.get(k)) for k in ("tests", "failures", "errors", "skipped")
            }
    summary["tests"] = suite_results
    print("Results", summary["samples"], summary["robot"], flush=True)
    print("Transactions", summary["transactions"]["totals"], flush=True)
    if not draft:
        assert len(suite_results) == 4
        assert "timing" in summary
        assert all(
            not t["errors"] and not t["failures"] for t in suite_results.values()
        )
        assert len(facts) == 6
    save(STORE / ("draft-summary.json" if draft else "summary.json"), summary)
    return summary


if __name__ == "__main__":
    pack("--draft" in sys.argv)
