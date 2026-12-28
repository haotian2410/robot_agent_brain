"""Paired offline preflight of each edit head and argument adapter on independent corpora.

Uses actual frozen vectors' readouts and Stanza outputs. Each distinct authorized
operation is compiled once per parser. No thresholds are learned from these cases.
"""

from collections import Counter
from itertools import product
import sys

from judge46 import Judge, load
from locked_r2 import R2, ROOT, checked
from paths46 import save, read, digest
from runtime46 import Engine, reason
from fastedit_r2 import Revised
from slots46 import Abstain
from stanza_slots import Token
from robot_agent_brain.web.protocol import validate_web_scene
from score_pairs import APPROACHES, EDIT_GROUPS, empty_check, TOLERANCE

A = R2 / "audit"


def preview(engine, event, operation):
    scene = validate_web_scene(event["before"])
    tokens = [Token(**v) for v in event["route"]["ud"]["tokens"]]
    trace = {"semantic_ms": 0}
    try:
        _, _, doc = engine.edit(event["text"], operation, tokens, scene, trace)
        return dict(accepted=True, binding=trace.get("binding"), operation=operation, scene=doc)
    except (ValueError, LookupError, Abstain) as exc:
        return dict(accepted=False, reason=reason(exc), operation=operation)


def grade(judge, event, result, want):
    """Expected fields are accessed only after plan and preflight have returned."""
    if not result["accepted"]:
        return {**result, "hit": False}
    doc = result.pop("scene")
    ref = judge.compare(event["before"], doc, want)
    errors = ref["errors"]
    if result["operation"] != want["operation"]:
        errors.append("operation")
    if isinstance(want.get("reference"), int) and result["binding"]["reference"] != want["reference"]:
        errors.append("anchor")
    if want.get("touching") and abs(ref["info"].get("gap_mm", float("inf"))) > 1000 * TOLERANCE:
        errors.append("untouched")
    if want.get("initial_state") == "empty":
        empty_check(judge, {"after": doc}, ref["info"], errors)
    return dict(**result, errors=errors, hit=not errors, preview_hash=digest(doc))


def replay(judge, engines, row):
    events = {k: load(ROOT / row[k]["proof"])["turns"][0] for k in APPROACHES}
    source = events["new"]
    for event in events.values():
        assert event["text"] == row["text"]
        assert event["before"] == source["before"]
        assert event["route"].get("ud") == source["route"].get("ud")
    attempts = {}
    out = dict(id=row["id"], text=row["text"], group=row["group"])
    for head, parser in product(APPROACHES, repeat=2):
        tr = events[head]["route"]
        gate = tr.get("gate", {})
        if gate.get("lane") != "edit":
            plan = dict(accepted=False, hit=False, reason=tr.get("reason") or "not_edit")
        else:
            op = gate["operation"]
            key = (op, parser)
            if key not in attempts:
                raw = preview(engines[parser], source, op)
                attempts[key] = grade(judge, source, raw, row["want"])
            plan = attempts[key]
        col = head + "_" + parser
        out[col] = plan
        if head == parser:
            out[col + "_observed"] = dict(hit=row[head]["hit"], accepted=row[head]["fast"])
    return out


def main(groups):
    checked()
    judge = Judge()
    engines = {"old": Engine(judge.lab.svc.app), "new": Revised(judge.lab.svc.app)}
    try:
        for group in groups:
            dataset = read(A / (group + ".json"))
            if group == "fresh":
                dataset = [x for x in dataset if x["group"] in EDIT_GROUPS]
            rows = [replay(judge, engines, x) for x in dataset]
            assert len(rows) == {"edits": 220, "fresh": 160, "supplement": 40}[group]
            columns = {}
            for head, parser in product(APPROACHES, repeat=2):
                c = head + "_" + parser
                misses = Counter(x[c]["reason"] for x in rows if not x[c]["accepted"])
                diff = []
                if head == parser:
                    diff = [
                        x["id"]
                        for x in rows
                        if any(x[c][n] != x[c + "_observed"][n] for n in ["hit", "accepted"])
                    ]
                columns[c] = dict(
                    hit=sum(x[c]["hit"] for x in rows),
                    accepted=sum(x[c]["accepted"] for x in rows),
                    misses=misses,
                    differs_from_paired=diff,
                    unsafe=[x["id"] for x in rows if x[c]["accepted"] and not x[c]["hit"]],
                )
            save(A / ("factorial-" + group + ".json"), dict(summary=columns, rows=rows))
            print(
                group,
                {
                    k: [v["hit"], v["accepted"], v["differs_from_paired"], v["unsafe"]]
                    for k, v in columns.items()
                },
                flush=True,
            )
    finally:
        for engine in engines.values():
            engine.close()
        judge.close()


if __name__ == "__main__":
    main(sys.argv[1:] or ["edits", "fresh", "supplement"])
