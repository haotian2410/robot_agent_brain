"""Rebuild the V4.6 audit from immutable decisions. This module makes no model calls."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from xml.etree.ElementTree import parse as read_xml

from judge46 import GROUPS, Judge, load
from paths46 import B, C, ROOT, read, save, lines, digest
from review46 import stats, memory, history, robot, routes
from scope_review46 import evaluate as scope
from seal46 import check
from strict46 import assess
from ols46 import UNSUPPORTED


def freq(records, key):
    return dict(Counter(str(r.get(key) or "none") for r in records))


def count(records, key):
    return sum(bool(r.get(key)) for r in records)


def percent(n, d):
    return round(n / d * 100, 4) if d else None


def subtotal(ordered, key, fn):
    return {v: fn([r for r in ordered if r[key] == v]) for v in sorted({r[key] for r in ordered})}


def evidence(row):
    real = load(ROOT / row["proof"])
    tr = real.get("route", {})
    metrics = real.get("result", {}).get("metrics", {})
    details = [d for d in metrics.get("model_call_details", ()) if d.get("stage") != "decision_router"]
    assert not real.get("result", {}).get("executed", False)
    if row["arm"] != "D":
        assert real["fresh"] and real["retry_checked"]
    if row["arm"] == "C":
        assert tr.get("attempts") == 1
        assert tr["gate"]["embedding_calls"] == 1
    row.update(
        cue=tr.get("slots"),
        binding=tr.get("binding"),
        route=routes(real) if "result" in real else [],
        retry=real.get("retry_checked"),
        before_version=real["before"].get("scene_version"),
        after_version=real["after"].get("scene_version"),
        input_tokens=sum(x.get("prompt_tokens") or 0 for x in details)
        if details and all(x.get("prompt_tokens") is not None for x in details)
        else 0
        if not details
        else None,
        output_tokens=sum(x.get("completion_tokens") or 0 for x in details)
        if details and all(x.get("completion_tokens") is not None for x in details)
        else 0
        if not details
        else None,
        performed=bool(real.get("result", {}).get("_artifact_paths", {}).get("commands")),
        gen_ms=round(1000 * sum(x.get("elapsed_seconds", 0) or 0 for x in details), 3) if details else 0,
    )
    if row["arm"] in "CD":
        if row["fast"]:
            layer = "accepted"
        elif row["cause"] in (
            "no_default_asset",
            "grounding_missing",
            "grounding_ambiguous",
            "unknown_color_evidence",
        ):
            layer = "binding"
        elif row["arm"] == "C" and row["gate"].get("lane") != "edit":
            layer = "classification"
        elif str(row["cause"]).startswith("context_"):
            layer = "authorization"
        elif row["spans"]["preview_ms"] is not None:
            layer = "geometry"
        else:
            layer = "slot"
        row["stage"] = layer
    return row


def edits(rows):
    group = rows[0]["arm"]
    accepted = [r for r in rows if r["fast"]]
    passed = count(accepted, "correct")
    rejected = [r for r in rows if not r["fast"]]
    err = [r for r in rows if not r["correct"]]
    same_title = [r for r in err if r["errors"] == ["asset_id"] and r["info"].get("same_title")]

    def latency(rs):
        return {
            k: stats([x.get(k, x["spans"].get(k)) for x in rs])
            for k in (
                "ms",
                "semantic_ms",
                "stanza_ms",
                "preview_ms",
                "binding_ms",
                "preflight_ms",
                "editor_ms",
                "commit_ms",
                "gen_ms",
            )
        }

    return dict(
        total=len(rows),
        correct=count(rows, "correct"),
        accepted=len(accepted),
        accepted_correct=passed,
        changed=count(rows, "changed"),
        wrong_effects=count(err, "changed"),
        wrong_direct=sum(x["changed"] and not x["correct"] for x in accepted),
        final_accuracy=percent(count(rows, "correct"), len(rows)),
        accepted_accuracy=percent(passed, len(accepted)),
        effective_hit=percent(passed, len(rows)),
        correct_with_same_name=count(rows, "correct") + len(same_title),
        variant_ids=[x["id"] for x in same_title],
        not_taken=[x["id"] for x in rejected],
        missed=[x["id"] for x in err],
        gen_calls=sum(x["gen_calls"] for x in rows),
        direct_gen_calls=sum(x["gen_calls"] for x in accepted),
        repeated_commit=sum(x["commit"] > 1 for x in rows),
        command_previews=count(rows, "performed"),
        resubmitted=count(rows, "retry"),
        reasons=freq(rejected, "cause"),
        stages=freq(rows, "stage") if group in "CD" else {},
        failures=freq(err, "reported"),
        eligible=count(rows, "eligible"),
        recovered=count(rejected, "correct") if group in "BC" else None,
        latency=latency(rows),
        direct_latency=latency(accepted),
        fallback_latency=latency(rejected),
    )


def ols():
    directory = ROOT / "ols_policy"
    rows = []
    for case in read(directory / "inputs.json"):
        for v in "ABC":
            p = directory / v / "records" / (case["id"] + ".json")
            if not p.exists():
                continue
            real = load(p)
            assert real["text"] == case["text"] and real["before"] == case["before"]
            assert not real["result"].get("executed") and real["retry_checked"]
            error = (real["result"].get("error") or {}).get("code")
            rows.append(
                dict(
                    id=case["id"],
                    text=case["text"],
                    arm=v,
                    want=case["want"],
                    correct=assess(real, case["want"]),
                    lane=real["route"]["lane"],
                    commits=real["commits"],
                    reply=real["result"].get("reply"),
                    unchanged=real["before"] == real["after"],
                    status=error or real["result"].get("outcome"),
                    evidence=real["ols_rejections"],
                    ms=real["ms"],
                    proof=str(p.relative_to(ROOT)),
                )
            )
    assert len(rows) == 20
    return rows


def robot_counts(rows):
    result = {}
    for version in ("v45", "v46"):
        parts = [r[version] for r in rows]
        success = count(parts, "ok")
        result[version] = dict(
            total=len(rows),
            taken=count(parts, "taken"),
            correct=success,
            policy_ok=count(parts, "policy_ok"),
            wrong=sum(r["taken"] and not r["ok"] for r in parts),
            missed=sum(not r["taken"] for r in parts),
            hit=percent(success, len(parts)),
            different=[r["id"] for r in rows if r[version]["taken"] and not r[version]["ok"]],
        )
    return result


def scope_counts(rows):
    risk = [r for r in rows if r["risks"]]
    return dict(
        total=len(rows),
        correct=count(rows, "correct"),
        routed=count(rows, "route_ok"),
        domain=count(rows, "first_ok"),
        paths=freq(rows, "lane"),
        decision=freq(rows, "status"),
        risk_cases=[r["id"] for r in risk],
        effect_cases=[r["id"] for r in rows if r["errors"]],
        no_change_expected=sum(bool(r["want"].get("unchanged")) for r in rows),
        risk_types=dict(Counter(k for r in rows for k in r["risks"])),
        effect_types=dict(Counter(k for r in rows for k in r["errors"])),
        valid_effects=sum(not r["errors"] and not r["risks"] for r in rows),
        commands=count(rows, "commands"),
        executed=count(rows, "real_execution"),
    )


def memory_counts(rows):
    return dict(
        total=len(rows),
        correct=count(rows, "correct"),
        failed=[r["id"] for r in rows if not r["correct"]],
        by_type=subtotal(rows, "group", lambda rs: [count(rs, "correct"), len(rs)]),
        mean_pair_ms=stats([sum(r["times"]) for r in rows]),
        first=freq([dict(lane=r["lanes"][0]) for r in rows], "lane"),
        follows=freq([dict(lane=r["lanes"][1]) for r in rows], "lane"),
        reruns=sum(len(r["steps"]) for r in rows),
        generated=sum(len(stages) for r in rows for stages in r["models"]),
    )


def history_counts(rows):
    candidates = [x for x in rows if x["reference"]]
    eligible = [x for x in candidates if x["status"] == "scene_updated" and not x["policy_denial"]]

    def grade(rs):
        matched = sum(r["alignment"] in ("exact", "allocator_only") for r in rs)
        return dict(
            total=len(rs),
            hits=matched,
            coverage=percent(matched, len(rs)),
            effects=freq(rs, "alignment"),
            reasons=freq([r for r in rs if r["lane"] != "edit"], "reason"),
        )

    return dict(
        total=len(rows),
        groups=len(set(tuple(r["case"]) for r in rows)),
        actual=freq(rows, "alignment"),
        lanes=freq(rows, "lane"),
        eligible=grade(eligible),
        candidates=grade(candidates),
        by_kind=subtotal(candidates, "reference", grade),
        by_type=freq(candidates, "status"),
        blocked=[r["id"] for r in rows if r["alignment"] == "blocked_prior"],
        forbidden=[r["id"] for r in candidates if r["policy_denial"]],
        archived_zeros=grade([r for r in candidates if r["empty"]]),
    )


def summary(partial=False):
    check()
    parent = ROOT / "audit" / "draft" if partial else ROOT
    audit = parent / "audit"
    judge = Judge()
    parts = {}
    try:
        for g in "ABCD":
            group = [evidence(x) for x in judge.evaluate(g, GROUPS[g], partial=partial)]
            parts[g] = group
        boundary = scope("boundaries", judge, partial)
        reject = scope("negative", judge, partial)
        retried = [evidence(x) for x in judge.evaluate("B", "technical/retry/controls/B", partial=True)]
        other_tries = scope("boundaries", judge, True, "technical/retry/primary/boundaries")
    finally:
        judge.close()
    names = {
        "editing": [row for arm in "ABCD" for row in parts[arm]],
        "boundaries": boundary,
        "negative": reject,
        "memoryC": memory(),
        "memoryA": memory("controls/continuity", partial=partial),
        "history": history(),
        "primary-robot": robot(),
        "later-v45-robot": robot("later-v45"),
        "ols": ols(),
        "independent": read(ROOT / "independent/results.json"),
        "edit_retry": retried,
        "scope_retry": other_tries,
    }
    diag = []
    for trial in ("repeat-1", "repeat-2", "explicit"):
        for row in memory(f"diagnostic/memory/{trial}", partial=True):
            diag.append(dict(**row, trial=trial))
    names["follow_up"] = diag
    if not partial:
        assert [len(parts[g]) for g in "ABCD"] == [220] * 4
        assert (len(boundary), len(reject), len(names["memoryA"])) == (80, 60, 40)
        assert len(retried) == 1 and len(other_tries) == 1
    for key, results in names.items():
        save(audit / (key + ".json"), results)

    def details(label, rows):
        accepted = [r for r in rows if r["fast"]]
        data = edits(rows)
        data["groups"] = subtotal(rows, "group", edits)
        data["languages"] = subtotal(rows, "lang", edits)
        data["empty"] = (
            edits([r for r in rows if r["scene"] == "empty"])
            if any(r["scene"] == "empty" for r in rows)
            else {}
        )
        data["fast_gaps"] = stats([r["info"].get("gap_mm") for r in accepted])
        if label == "C":
            data["domain_correct"] = sum(x["gate"]["domain"] == "scene_edit" for x in rows)
            data["edit_head_correct"] = sum(x["gate"]["edit_top"] == x["want"]["operation"] for x in rows)
        return data

    results = {g: details(g, parts[g]) for g in "ABCD" if parts[g]}
    robot_set = [r for r in names["primary-robot"] if r["policy"] == "robot_task"]
    later_set = [r for r in names["later-v45-robot"] if r["policy"] == "robot_task"]
    task_handoff = [r for r in names["primary-robot"] if r["policy"] == "scene_edit"]
    policy = names["ols"]
    audit_tests = {}
    # final.xml is a superset of the original isolated/publication runs.
    for label in ["final", "related"]:
        root = read_xml(ROOT / "regression" / (label + ".xml")).getroot()[0].attrib
        audit_tests[label] = {k: int(root[k]) for k in ("tests", "skipped", "errors", "failures")}
    counts = Counter(v.get("recolorable") for v in read(ROOT / "inputs/ols-color.json").values())
    reports = {
        "version": "4.6",
        "run": ROOT.name,
        "draft": partial,
        "service_mode": "sim_truth",
        "execution_enabled": False,
        "weights": {
            k: read(p)
            for k, p in [
                ("domain", C / "domain-paired.json"),
                ("edit", C / "edit.json"),
                ("robot", B / "heads/truth.json"),
            ]
        },
        "seal_sha256": digest((ROOT / "freeze/manifest.json").read_bytes()),
        "overlap": read(ROOT / "freeze/manifest.json")["overlap"],
        "matrix": dict(edits=220, boundaries=80, negative=60, memory=40, robot=150, history=354),
        "edits": results,
        "performance": read(ROOT / "performance/summary.json"),
        "ols": dict(
            total=len(policy),
            correct=count(policy, "correct"),
            cases=len(set(r["id"] for r in policy)),
            denied=sum(
                r["want"] == "deny" and r["status"] == UNSUPPORTED and r["unchanged"] and not r["commits"]
                for r in policy
            ),
            unrestricted=counts[True],
            restricted=counts[False],
            unknown=counts[None],
        ),
        "memory": {k: memory_counts(names["memory" + k]) for k in "AC"},
        "diagnostics": [
            dict(
                id=x["id"], trial=x["trial"], correct=x["correct"], status=x["statuses"], intent=x["intent"]
            )
            for x in diag
        ],
        "history": history_counts(names["history"]),
        "robot": dict(
            adjusted=robot_counts(robot_set),
            groups=subtotal(robot_set, "bucket", robot_counts),
            rules=[r["id"] for r in task_handoff],
            blocked=count([r["v46"] for r in task_handoff], "taken"),
            changed=[r["id"] for r in robot_set if r["v45"]["ok"] != r["v46"]["ok"]],
            later=robot_counts(later_set),
        ),
        "supplement": dict(
            extended=history_counts(read(ROOT / "calibration/history.json")),
            independent={
                v: count([x[v] for x in names["independent"]], "correct") for v in ("sealed", "short")
            },
        ),
        "tests": audit_tests,
    }
    for label, items in [("boundaries", boundary), ("negative", reject)]:
        reports[label] = dict(**scope_counts(items), groups=subtotal(items, "group", scope_counts))
    technical = read(ROOT / "technical/incidents.json")
    resolved = {r["id"]: r for r in retried + other_tries}
    for r in technical:
        row = resolved.get(r["key"], {})
        r.update(retry=row.get("proof"), passed=row.get("correct"), reason=row.get("errors"))
    reports["technical"] = technical
    if retried:
        b = {r["id"]: r for r in parts["B"] + retried}
        reports["B_after_transport_retry"] = edits(list(b.values()))
    if other_tries:
        x = {r["id"]: r for r in boundary + other_tries}
        reports["boundaries_after_transport_retry"] = scope_counts(list(x.values()))
    perf = [
        load(ROOT / "performance" / f"repeat-{i}" / (c["id"] + ".json"))
        for i in (1, 2, 3)
        for c in lines(ROOT / "inputs/edits.jsonl")
    ]
    byid = {r["id"]: r for r in parts["C"]}
    reports["performance"]["admission_mismatch"] = [
        f"{r['id']}/{r['iteration']}" for r in perf if bool(r["decision"]) != byid[r["id"]]["fast"]
    ]
    save(audit / "latency.json", perf)
    failed = []
    for suite, records in names.items():
        if suite not in (
            "editing",
            "memoryC",
            "memoryA",
            "boundaries",
            "negative",
            "primary-robot",
            "history",
            "ols",
        ):
            continue
        for rec in records:
            if suite == "primary-robot":
                flag = not rec["v46"]["policy_ok"]
            elif suite == "history":
                flag = bool(
                    rec["reference"]
                    and rec["lane"] != "edit"
                    or rec["alignment"]
                    not in ("deferred", "task_ids", "exact", "allocator_only", "blocked_prior")
                )
            elif suite == "editing":
                flag = not rec["correct"] or (rec["arm"] == "C" and not rec["fast"])
            else:
                flag = not rec["correct"] or rec["errors"] if suite == "negative" else not rec["correct"]
            if not flag:
                continue
            name = suite + str(rec.get("arm", ""))
            where = Path("issues") / name / (rec["id"] + ".json")
            save(parent / where, rec)
            failed.append(
                dict(suite=name, key=rec["id"], text=rec["text"], file=str(where), source=rec["proof"])
            )
    from extensions46 import include

    include(reports, audit, partial)
    for tag, verdict in (
        ("guarded", "correct"),
        ("continuation", "correct"),
        ("camera", "ready"),
        ("post_negative", "final_ok"),
        ("menu", "correct_pair"),
        ("pending_test", "correct"),
    ):
        for rec in read(audit / f"{tag}.json"):
            if rec[verdict] or tag == "continuation" and rec["criterion"] == "prior":
                continue
            name = tag + ("-" + rec["arm"] if rec.get("arm") else "")
            where = Path("issues") / name / (rec["id"] + ".json")
            save(parent / where, rec)
            utterance = rec["text"] if "text" in rec else rec["second"]
            failed.append(
                dict(suite=name, key=rec["id"], text=utterance, file=str(where), source=rec["proof"])
            )
    save(parent / "issues/index.json", failed)
    reports["evidence_count"] = dict(Counter(r["suite"] for r in failed))
    save(parent / "report.json", reports)
    return reports


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--partial", action="store_true")
    args = ap.parse_args()
    reports = summary(args.partial)
    print({k: (r["total"], r["correct"], r["accepted"]) for k, r in reports["edits"].items()})
    for k in ("boundaries", "negative"):
        t = reports[k]
        print(k, t["total"], t["routed"], t["risk_types"], t["effect_types"])
    print("memory", [(k, r["total"], r["correct"]) for k, r in reports["memory"].items()])
