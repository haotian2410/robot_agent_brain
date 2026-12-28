"""Isolate the release check from generation variance on the first frozen run.

Replay only first-run, single-U, one-effect plans blocked in the private
transaction. Never substitute the replay for either measured service run.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import sys

from edit46 import SceneManager, SceneEditPlan, validate_web_scene
from fastedit_r3 import FastEdit
from geometry_r3 import use_ledger
from guard_r3 import verify_constraints
from judge46 import Judge, load
from lock_r3 import checked, R3
from paths46 import ROOT, read, save, digest
from roles_r3 import Ledger, Abstain
from stanza_slots import Token


def replay(event, first, engine, row):
    calls = event["result"]["metrics"]["model_call_details"]
    utterances = [c for c in calls if c["stage"] == "task_understanding"]
    if len(utterances) != 1:
        return "not_one_understanding"
    (call,) = utterances
    data = first / "round2/new/runtime"
    path = data / "traces/task_understanding" / (call["request_id"] + ".json")
    trace = read(path)
    assert trace["task_id"] == event["task_id"]
    assert trace["call"]["request_id"] == call["request_id"]
    for field in ("prompt_sha256", "schema_sha256"):
        if call.get(field):
            assert trace["call"][field] == call[field]
    row["trace"] = str(path.relative_to(first))
    if not (trace.get("expanded") or {}).get("scene_edit"):
        return "not_one_edit"
    edit = SceneEditPlan.model_validate(trace["expanded"]["scene_edit"])
    if len(edit.operations) != 1:
        return "multiple_operations"
    route = event["route"]
    marks = route.get("ud", {})
    ledger = Ledger(event["text"], engine.names, dict(lane="full", ud=marks))
    ledger.evidence_ids = tuple(route.get("prior_object_grants", ()))
    gate = route.get("gate", {})
    if gate.get("lane") == "edit" and marks.get("tokens"):
        try:
            ledger.slots(gate["operation"], [Token(**t) for t in marks["tokens"]])
        except Abstain as reason:
            row["exit"] = str(reason)
    before = validate_web_scene(event["before"])
    with use_ledger(ledger):
        binder = engine.binder
        result = binder.editor.edit_result(edit, before, defaults=binder.defaults)
        doc = SceneManager(before).apply_patch(result.patch).raw_document()
    snapshots = data / "published" / event["session"] / "requests"
    archived = [
        packet["after"]
        for packet in map(read, snapshots.glob("*/private_attempt.json"))
        if packet["request"] == event["request"]
    ]
    if len(archived) != 1 or doc != archived[0]:
        return "private_snapshot_differs"
    row.update(snapshot=digest(doc), same_candidate=True)
    try:
        issue = verify_constraints(
            ledger, binder, dict(before=event["before"], after=doc)
        )
    except (ValueError, LookupError) as err:
        row["failure"] = str(err)[:150]
        issue = (
            "unconfirmed_position"
            if route.get("placement_evidence")
            else "unconfirmed_target"
        )
    row.update(replay=issue, claims=ledger.trace.get("role_color_checks"))
    return "blocked" if issue else "allowed"


def main(first):
    stamp = checked()
    if first == ROOT or first.parent != ROOT.parent:
        raise ValueError("first run directory must be a sibling")
    result = []
    j = Judge()
    engine = FastEdit(j.lab.svc.app)
    try:
        for p in sorted((first / "round2/new").glob("*/records/*.json")):
            for event in load(p).get("turns", []):
                reason = event["route"].get("blocked_by_evidence")
                if not reason:
                    continue
                assert not event["commits"] and event["before"] == event["after"]
                row = dict(
                    id=event["id"],
                    text=event["text"],
                    original=reason,
                    proof=str(p.relative_to(first)),
                )
                try:
                    row["status"] = replay(event, first, engine, row)
                except (ValueError, LookupError) as ex:
                    row.update(status="cannot_reconstruct", error=str(ex)[:160])
                result.append(row)
    finally:
        engine.close()
        j.close()
    summary = Counter(x["status"] for x in result)
    print(summary, [r["id"] for r in result if r["status"] == "allowed"])
    save(
        R3 / "audit/guard-comparison.json",
        dict(first=first.name, lock=stamp, counts=summary, rows=result),
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
