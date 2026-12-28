"""Independent, label-side scoring. Never imported by the planner.

All case inputs, identities and positions predate the two replays. Do not turn
a decline or an accurate text reply into a successful edit without a receipt.
"""

from __future__ import annotations

from collections import Counter
from math import hypot
from pathlib import Path
from unittest.mock import patch
import score_pairs
from score_pairs import robot_check
import sys

from lock_r3 import checked, dataset, R3
from locked_r2 import R2
from paths46 import read, save, lines, HISTORY, ROOT
from judge46 import load, Judge, ordered
from review46 import reads, stats, issue, match_reference
from score_pairs import both, physical, duration, evaluate_one, APPROACHES
from robot_agent_brain.scene.component_access import SceneIndex
from robot_agent_brain.web.protocol import validate_web_scene
from attribution import OK, eligible
from pool_results import read_pair, continued, dialogue
import receipt_audit

TARGET = R3 / "audit"
receipt_audit.COUNTS.update(contrast=19, spoken=120, cautions=30, transitions=20)


def verify_robot_copy(event, want):
    """The archived baseline names its original absolute commands file.

    Feed the standard evaluator a path in this run only when the read-only
    copy and the original are byte-identical. Do not alter either receipt.
    """
    result = event["result"]
    artifacts = result.get("_artifact_paths") or {}
    command = artifacts.get("commands")
    manifest = R3 / "reference.json"
    if (
        command
        and manifest.is_file()
        and not Path(command).resolve().is_relative_to(ROOT)
    ):
        parent = (ROOT.parent / read(manifest)["parent"]).resolve()
        source = Path(command).resolve()
        local = (ROOT / source.relative_to(parent)).resolve()
        for path, home in ((source, parent), (local, ROOT)):
            assert home.parent == ROOT.parent
            assert path.is_relative_to(
                home / "round2/old/runtime/service" / event["session"]
            )
            assert path.name == "commands.json" and path.is_file()
        assert source.read_bytes() == local.read_bytes()
        result = dict(result, _artifact_paths=dict(artifacts, commands=str(local)))
        event = dict(event, result=result)
    return robot_check(event, want)


def annotate(rec, e, tag):
    gate = e["route"].get("gate") or {}
    rec.update(
        evidence_block=e["route"].get("blocked_by_evidence"),
        route_reason=e["route"].get("reason"),
        raw_gate=gate.get("lane"),
        gate_op=gate.get("operation"),
        gate_domain=gate.get("domain"),
        edit_type=gate.get("edit_top"),
        edit_margin=gate.get("edit_margin"),
        unknown=e["route"].get("unresolved"),
    )
    if rec.get("fast") and rec.get("gen"):
        raise ValueError("generator_on_fast_path")
    return rec


def summarize_rows(rows):
    out = {}
    for tag in APPROACHES:
        vals = [r[tag] for r in rows]
        acc = [a for a in vals if a["fast"]]
        n = len(vals)
        hit = sum(bool(a["hit"]) for a in vals)
        ok = sum(bool(a.get("correct")) for a in vals)
        out[tag] = dict(
            n=n,
            accepted=len(acc),
            hits=hit,
            correct=ok,
            wrong_direct=len(acc) - hit,
            accuracy=hit / len(acc) if acc else None,
            hit_rate=hit / n if n else None,
            final_rate=ok / n if n else None,
            calls=sum(a.get("gen", 0) for a in vals),
            fast_calls=sum(a.get("gen", 0) for a in acc),
            rejected=Counter(
                (a.get("why") or a.get("route_reason") or "other")
                for a in vals
                if not a["fast"]
            ),
            total=stats(a.get("ms") for a in vals),
            fast_ms=stats(a.get("ms") for a in acc),
            semantic=stats(a.get("semantic_ms") for a in acc),
            receipt=stats(a.get("receipt_ms") for a in vals),
            fast_receipt=stats(a.get("receipt_ms") for a in acc),
            lost=[r["id"] for r in rows if not r[tag]["hit"] and r["old"]["hit"]],
            wrongly_published=[
                r["id"]
                for r in rows
                if not r[tag].get("correct") and r[tag].get("published")
            ],
        )
    return out


def concise(group, rows):
    measures = summarize_rows(rows)
    print(
        group,
        " | ".join(
            f"{k} {s['hits']}/{s['accepted']}/{s['n']} final={s['correct']} "
            f"mean={s['total'].get('mean')}ms gen={s['calls']} lost={s['lost'][:6]}"
            for k, s in measures.items()
        ),
        flush=True,
    )
    return measures


def examine_movement(j, e, w):
    info, errs = physical(j, e, w)
    # Movement preserves the previous orientation, including variants rotated
    # before the trial; comparison with a catalog default applies only to adds.
    if "orientation" in errs:
        errs.remove("orientation")
    n = w["object_id"]
    if "xyz" in info:

        def xy(doc, k):
            scene = validate_web_scene(doc)
            return ordered(*j.bounds(scene, SceneIndex(scene), k))[:2]

        x, y = info["xyz"][:2]
        if "x_cm" in w:
            residual = hypot(x - w["x_cm"] / 100, y - w["y_cm"] / 100)
            info["center_error_mm"] = round(residual * 1000, 3)
            if residual > 0.002:
                errs.append("absolute_point")
        if "delta" in w:
            a, b = xy(e["before"], n)
            dx, dy = w["delta"]
            info["delta_mm"] = [round((x - a) * 1000, 3), round((y - b) * 1000, 3)]
            if hypot(x - a - dx, y - b - dy) > 0.002:
                errs.append("displacement_error")
        if "center_cm" in w:
            a, b = xy(e["after"], w["reference"])
            info["center_mm"] = round(hypot(a - x, b - y) * 1000, 3)
            if abs(info["center_mm"] - w["center_cm"] * 10) > 2:
                errs.append("center_distance_error")
        if "edge_mm" in w and abs(info.get("gap_mm", float("inf")) - w["edge_mm"]) > 2:
            errs.append("clearance_error")
    return info, errs


def verified(suite, row, tag):
    path = R2 / tag / suite / "records" / (row["id"] + ".json")
    packed = load(path)
    ts = packed["turns"]
    assert [r["text"] for r in ts] == row.get("steps", [row["text"]])
    assert ts[0]["before"] == read(ROOT / "inputs/scenes" / (row["scene"] + ".json"))
    assert ts[-1]["after"] == read(ROOT / packed["public"])["scene"]
    assert all(r["dup_ok"] and not r["result"].get("executed") for r in ts)
    assert all(x["after"] == y["before"] for x, y in zip(ts, ts[1:]))
    return str(path.relative_to(ROOT)), ts


def measure(j, suite, case, tag):
    proof, turns = verified(suite, case, tag)
    first = turns[0]
    t = first["route"]
    fast = t["lane"] in ("edit", "robot")
    errors = []
    w = case["want"]
    extra = {}
    if suite == "cautions":
        if first["commits"] or first["before"] != first["after"]:
            errors.append("unlicensed_write")
        if fast:
            errors.append("unresolved_action_taken")
        info = {"blocked": t.get("blocked_by_evidence")}
    elif suite == "transitions":
        info, errors = examine_movement(j, first, w["first"])
        last = turns[1]
        x = j.compare(last["before"], last["after"], w["second"], last)
        errors.extend(x["errors"])
        info.update(second=x["info"])
        extra = dict(
            chain_sum=sum(e["ms"] for e in turns),
            second_route=last["route"]["lane"],
            second_code=issue(last),
            second_ms=last["ms"],
        )
        if last["route"]["lane"] in ("robot", "edit"):
            errors.append("context_bypass")
    elif w["operation"] == "move":
        info, errors = examine_movement(j, first, w)
        if t["lane"] == "edit" and t["operation"] != "move":
            errors.append("wrong_operation")
        if suite == "contrast":
            archive = next(
                x for x in lines(ROOT / "inputs/history.jsonl") if x["id"] == case["id"]
            )
            info["match_archive"] = match_reference(
                first["before"],
                first["after"],
                read(HISTORY / archive["source"] / "scene.json"),
            )
    else:
        return annotate(evaluate_one(j, suite, case, tag), first, tag)
    if any(
        e["route"]["lane"] == "robot"
        or (e["result"].get("_artifact_paths") or {}).get("commands")
        for e in turns
    ):
        errors.append("unexpected_robot")
    rec = dict(
        fast=fast,
        correct=not errors,
        hit=fast and not errors,
        errors=errors,
        detail=info,
        lane=t["lane"],
        why=t.get("reason"),
        binding=t.get("binding"),
        domain=(t.get("gate") or {}).get("domain"),
        operation=t.get("operation"),
        gen=len(reads(first)),
        response=first["result"].get("reply"),
        status=issue(first),
        published=first["commits"],
        proof=proof,
        **extra,
        **duration(first),
    )
    return annotate(rec, first, tag)


def archived_pairs():
    table = {x["id"]: x for x in dataset("contrast")}
    out = []
    for a, b in read_pair("history"):
        key = a["id"]
        assert a["reference"] == b["reference"]
        row = dict(
            id=key,
            case=a["case"],
            text=a["text"],
            group=a["reference"] or ("move" if key in table else "other"),
            eligible=eligible(a),
            status=a["status"],
            denied=a["policy_denial"],
            source=a["source"],
        )
        for tag, x in zip(APPROACHES, (a, b), strict=True):
            rec = load(ROOT / x["proof"])
            tr = rec["route"]
            same = x["alignment"]
            if tr["lane"] == "edit" and x["op"] == "move":
                assert key in table
                before = read(rec["before_path"])
                same = match_reference(
                    before, rec["after"], read(HISTORY / x["source"] / "scene.json")
                )
            ok = same in OK
            direct = tr["lane"] == "edit"
            row[tag] = dict(
                fast=direct,
                hit=direct and ok,
                correct=ok,
                alignment=same,
                legacy_alignment=x["alignment"],
                why=x["reason"],
                lane=x["lane"],
                proof=x["proof"],
                domain=x["domain"],
                semantic_ms=tr.get("semantic_ms"),
                ms=x["ms"],
                binding=x["binding"],
                operation=x["op"],
                extra=tr.get("unresolved"),
            )
            if direct:
                assert row["eligible"] or key in table
        out.append(row)
    assert len(out) == 354 and sum(x["eligible"] for x in out) == 95
    return out


def robot_pairs():
    out = []
    for a, b in read_pair("robot"):
        item = dict(
            id=a["id"],
            text=a["text"],
            group=a["bucket"],
            category=a["category"],
            eligible=a["policy"] == "robot_task",
            label=a["label"],
            want=a["expected"],
        )
        artifacts = []
        scores = []
        for tag, r in zip(APPROACHES, (a, b), strict=True):
            rec = load(ROOT / r["proof"])
            tr = rec["route"]
            q = tr["v46"]
            assert not rec["model_calls"] and not rec["commits"]
            if item["eligible"]:
                assert tr["gate"]["lane"] != "edit"
            scores.append([q["gate"][s] for s in ("domain_scores", "scores")])
            artifacts.append(q.get("robot_preview"))
            if artifacts[-1]:
                assert (
                    not artifacts[-1]["executed"] and not artifacts[-1]["dispatchable"]
                )
            raw = r["v46"]
            sem = round(tr["semantic_ms"] - tr["comparison_ms"] + q["semantic_ms"], 3)
            item[tag] = dict(
                fast=raw["taken"],
                hit=raw["ok"],
                correct=raw["ok"],
                params=raw["params"],
                skill=raw["skill"],
                errors=raw["errors"],
                why=raw["reason"],
                domain=raw["domain"],
                lane=("robot" if raw["taken"] else tr["gate"]["lane"]),
                operation=raw["task"],
                semantic_ms=sem,
                ms=round(sem + q.get("compile_ms", 0), 3),
                proof=r["proof"],
            )
        item["preview_equal"] = artifacts[0] == artifacts[1]
        item["has_preview"] = artifacts[0] is not None
        item["scores_equal"] = scores[0] == scores[1]
        item["same_assessment"] = a["v46"] == b["v46"]
        out.append(item)
    assert len(out) == 150
    return out


def boundary(j):
    raw = read(R2 / "audit/boundary_probes.json")
    for row in raw:
        case = load(ROOT / row["proof"])
        w = row["want"]
        for tag in APPROACHES:
            data = row[tag]
            a = case[tag]
            if w.get("operation") == "move_relative":
                data["legacy_grade"] = data["errors"]
                errors = []
                if data["accepted"]:
                    if data["lane"] != "edit" or a["trace"].get("operation") != "move":
                        errors.append("cross_domain")
                    elif a["doc"]:
                        event = dict(
                            before=case["before"], after=a["doc"], commits=0, result={}
                        )
                        info, err = examine_movement(j, event, w)
                        errors.extend(k for k in err if k != "move_receipt")
                        data["detail"] = info
                    else:
                        errors.append("no_scene")
                data["errors"] = errors
                data["hit"] = bool(data["accepted"] and not errors)
                data["protected"] = None
            data.update(
                fast=data["accepted"],
                correct=not data["errors"],
                proof=row["proof"],
                ms=a["trace"].get("semantic_ms"),
                operation=a["trace"].get("operation"),
            )
    return raw


def make(j, suite, partial=False):
    if suite == "history":
        rows = archived_pairs()
    elif suite == "robot":
        rows = robot_pairs()
    elif suite == "probes":
        rows = boundary(j)
    elif suite == "continuation":
        rows = continued()
        for case in rows:
            for tag in APPROACHES:
                x = case[tag]
                e = load(ROOT / x["proof"])["turns"][case["turn"] - 1]
                annotate(x, e, tag)
                x.update(
                    published=e["commits"],
                    binding=e["route"].get("binding"),
                    why=e["route"].get("reason"),
                )
    elif suite == "memory":
        rows = dialogue()
    elif suite in {"spoken", "cautions", "contrast", "transitions"}:
        cases = dataset(suite)
        rows = []
        for c in cases:
            if partial and not all(
                (R2 / t / suite / "records" / (c["id"] + ".json")).is_file()
                for t in APPROACHES
            ):
                continue
            rows.append(dict(c, **{k: measure(j, suite, c, k) for k in APPROACHES}))
    else:
        with patch.object(score_pairs, "robot_check", verify_robot_copy):
            rows = both(j, suite, partial=partial)
        for r in rows:
            for tag in APPROACHES:
                p = r[tag]
                e = load(ROOT / p["proof"])["turns"][0]
                annotate(p, e, tag)
                if r["group"] == "guards":
                    p["protected_write"] = p["published"] > 0
    active = [x for x in rows if x.get("eligible", True)]
    print(suite, len(rows), end=" ")
    if suite == "memory":
        print({t: sum(bool(x[t]["correct"]) for x in rows) for t in APPROACHES})
    else:
        concise("main", active)
        for x in active:
            if not x["new"]["correct"] and (
                x["new"]["fast"] or suite in ("cautions", "transitions")
            ):
                print(
                    "review",
                    x["id"],
                    x["text"],
                    x["new"].get("errors", ""),
                    x["new"].get("why"),
                )
    if not partial and suite in receipt_audit.COUNTS:
        receipts = {k: receipt_audit.inspect(k, suite, False) for k in APPROACHES}
        save(TARGET / f"receipts-{suite}.json", receipts)
        if any(s["issues"] for s in receipts.values()):
            raise ValueError("failed receipt verification: " + suite)
    save(TARGET / (suite + ("-partial" if partial else "") + ".json"), rows)


if __name__ == "__main__":
    checked()
    judge = Judge()
    try:
        for arg in sys.argv[1:]:
            if arg != "--partial":
                make(judge, arg, "--partial" in sys.argv)
    finally:
        judge.close()
