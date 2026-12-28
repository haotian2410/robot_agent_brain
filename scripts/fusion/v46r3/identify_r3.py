"""Disentangle the gate and the downstream parser in isolated, paired replays.

Reuse the saved tokens. Where a counterfactual head permits the *same* operation
as a factual head, the full observed verdict is kept. Different actions only
get credit on a checked, label-independent preview followed by external scoring.
Counterfactuals are diagnostic; they can never authorize a write.
"""

from collections import Counter
from contextlib import ExitStack
import sys

from assess_r3 import examine_movement
from attribution import OK
from fastedit_r2 import Revised
from fastedit_r3 import FastEdit
from judge46 import Judge, load
from lock_r3 import checked, R3
from paths46 import ROOT, HISTORY, read, save, digest
from review46 import match_reference
from robot_agent_brain.web.protocol import validate_web_scene
from runtime46 import reason
from score_pairs import APPROACHES, metric_check, empty_check
from stanza_slots import Token, Abstain

AUDIT = R3 / "audit"
SETS = {"history", "edits", "fresh", "supplement", "spoken", "contrast"}


def rows(suite):
    out = read(AUDIT / f"{suite}.json")
    if suite == "history":
        return [x for x in out if x["eligible"]]
    return [x for x in out if x["group"] not in {"guards", "move_robot"}]


def correct_preview(judge, case, old, new, tr):
    if "source" in case:
        return (
            match_reference(old, new, read(HISTORY / case["source"] / "scene.json"))
            in OK
        )
    w = case["want"]
    if w["operation"] == "move":
        e = dict(before=old, after=new, commits=0, result={})
        _, errors = examine_movement(judge, e, w)
        return not set(errors).difference({"move_receipt"})
    verdict = judge.compare(old, new, w)
    errors, info = verdict["errors"], verdict["info"]
    if w.get("center_cm") is not None or w.get("x_cm") is not None:
        metric_check(judge, new, info, w, errors)
    if w.get("initial_state") == "empty":
        empty_check(judge, {"after": new}, info, errors)
    if w.get("touching") and abs(info.get("gap_mm", float("inf"))) > 2:
        errors.append("touching")
    if (
        type(w.get("reference")) is int
        and tr.get("binding", {}).get("reference") != w["reference"]
    ):
        errors.append("identity")
    return not errors


def parse_stage(tr):
    if not tr.get("gate"):
        return "state"
    if tr["gate"]["lane"] != "edit":
        return "domain" if tr["gate"]["domain"] != "scene_edit" else "operation"
    if tr["lane"] == "edit":
        return "direct"
    if tr.get("blocked_by_evidence"):
        return "evidence"
    if tr["lane"] == "diagnostic":
        return "diagnostic"
    if "slots" not in tr:
        return "roles"
    if "binding" not in tr:
        return "binding"
    return "preview"


def rebind(judge, engine, text, tokens, doc, op, r):
    if op == "move" and isinstance(engine, Revised):
        return dict(ok=False, exit="unsupported_by_old_grammar")
    tr = {"semantic_ms": 0}
    try:
        _, _, after = engine.edit(
            text, op, [Token(**d) for d in tokens], validate_web_scene(doc), tr
        )
    except (ValueError, LookupError, Abstain) as exc:
        return dict(ok=False, exit=reason(exc))
    ok = correct_preview(judge, r, doc, after, tr)
    return dict(
        ok=ok, exit=None if ok else "preview_mismatch", fingerprint=digest(after)
    )


def check_one(judge, engines, r):
    data = {}
    for t in APPROACHES:
        proof = load(ROOT / r[t]["proof"])
        data[t] = proof["turns"][0] if "turns" in proof else proof
        assert data[t]["text"] == r["text"]
    pair = {k: data[k]["route"] for k in APPROACHES}
    assert pair["old"].get("ud") == pair["new"].get("ud")
    before = {}
    for k, e in data.items():
        before[k] = read(e["before_path"]) if "before_path" in e else e["before"]
        if "before_sha" in e:
            assert digest(before[k]) == e["before_sha"]
    assert before["old"] == before["new"]
    expected = r["want"]["operation"] if "want" in r else r["group"]
    gates = {k: (v.get("gate") or {}) for k, v in pair.items()}
    selected = {
        k: g.get("operation") if g.get("lane") == "edit" else None
        for k, g in gates.items()
    }
    row = dict(
        id=r["id"],
        group=r["group"],
        text=r["text"],
        expected=expected,
        selected=selected,
        stages={k: parse_stage(e) for k, e in pair.items()},
        observed={k: r[k]["hit"] for k in pair},
    )
    for field in ("scores", "domain_scores"):
        assert gates["old"].get(field) == gates["new"].get(field)
    cache = {}

    def estimate(parser, op):
        if not op or op != expected or not pair[parser].get("ud"):
            return dict(ok=False, exit="not_eligible")
        if selected[parser] == op:
            return dict(ok=r[parser]["hit"], exit=r[parser].get("why"), observed=True)
        key = (parser, op)
        if key not in cache:
            cache[key] = rebind(
                judge,
                engines[parser],
                r["text"],
                pair[parser]["ud"]["tokens"],
                before[parser],
                op,
                r,
            )
        return cache[key]

    for k in APPROACHES:
        row[k + "_fixed"] = estimate(k, expected)
        for parser in APPROACHES:
            a = estimate(parser, selected[k])
            if k == parser:
                assert a["ok"] == r[k]["hit"]
            row[k + "_" + parser] = a
    return row


def run(groups):
    checked()
    with ExitStack() as stack:
        engines = {}
        for k, c in (("old", Revised), ("new", FastEdit)):
            lab = Judge()
            stack.callback(lab.close)
            engines[k] = c(lab.lab.svc.app)
            stack.callback(engines[k].close)
        for suite in groups:
            assert suite in SETS
            table = [check_one(lab, engines, r) for r in rows(suite)]
            totals = {
                f: sum(r[f]["ok"] for r in table)
                for f in (
                    "old_old",
                    "old_new",
                    "new_old",
                    "new_new",
                    "old_fixed",
                    "new_fixed",
                )
            }
            profile = {t: Counter(r["stages"][t] for r in table) for t in APPROACHES}
            print(suite, len(table), totals, profile, flush=True)
            save(
                AUDIT / f"factor-{suite}.json",
                dict(rows=table, totals=totals, profile=profile),
            )


if __name__ == "__main__":
    run(sys.argv[1:] or sorted(SETS))
