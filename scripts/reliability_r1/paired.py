"""Replay the final V4.8 wires, not V4.7 or a reconstructed prompt.

Use exactly matching archived JSON requests. If one byte in the prompt,
schema, ordering or user evidence changes, record a mismatch and stop that case.
The actual JEV is local. No text generation or model acting as a judge.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import integrated

GUARD = "ae886d26896b1edd4a1c748f678eb774e5b237102878fd1ee3dd9599f51391b8"


def guard_module(frozen):
    path = frozen / "replay_guard.py"
    if hashlib.sha256(path.read_bytes()).hexdigest() != GUARD:
        raise RuntimeError("V4.8 replay checker changed")
    spec = importlib.util.spec_from_file_location("frozen_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compare():
    if not __debug__:
        raise RuntimeError("verification requires assertions")
    integrated.endpoints(fast=True)
    from cohort48 import OUT, selected
    from extension47 import grade
    from paths46 import ROOT, digest, read, save
    from policy48 import activate

    frozen = Path(os.environ["R1_SOURCE"]) / "var/fusion-v48/20261227-201750"
    raw = (frozen / "raw").resolve()
    checker = guard_module(frozen)
    baseline = {x["id"]: x for x in read(frozen / "verified.json")}
    run = uuid4().hex
    dest = OUT / "paired" / run
    checker.LABS = ROOT / "paired" / run
    client = None
    cases = []
    with integrated.integration(), checker.no_chat():
        try:
            for case in selected():
                key = case["id"]
                answer = baseline[key]
                card = read(frozen / answer["source"])
                assert card["sha"] == digest(card["record"])
                packet = card["record"]["packet"]
                assert case["steps"] == answer["steps"] and case["want"] == answer["want"]
                with patch.object(checker, "ROOT", raw):
                    groups = [
                        [
                            checker.trace(raw / "guard", packet["runtime"], t, m)
                            for m in checker.model_calls(t)
                        ]
                        for t in checker.turns(packet)
                    ]
                if client is None:
                    client = checker.Guard("guard", checker.LABS / "services" / uuid4().hex)
                row = {
                    "id": key,
                    "source": answer["source"],
                    "source_sha": card["sha"],
                    "cohort": answer["set"],
                    "before": answer["two"],
                    "before_with_answer": answer["after"],
                }
                try:
                    new, proof = client.replay(case, packet, groups)
                    record = checker.record(case, packet, new, proof)
                    old, current = record["original"], record["guard"]

                    # The response text may be translated/redacted. Compare the
                    # semantic grade, actual object changes and every commit.
                    def effects(report, raw_packet):
                        return [
                            (t["scene"], t["commits"], t["lane"], raw["result"]["outcome"])
                            for t, raw in zip(report["turns"], checker.turns(raw_packet), strict=True)
                        ]

                    row.update(
                        status=record["status"],
                        same_effects=effects(old, packet) == effects(current, new),
                        same_diagnostic=[t["result"] for t in old["turns"]]
                        == [t["result"] for t in current["turns"]],
                        after=current["grade"]["correct"],
                        after_with_answer=current["strict_after"],
                        result_changes=record["changed_turns"],
                        turns=len(proof),
                        calls=sum(len(p["reused"]) for p in proof),
                        unexpected=current["safety"]["published_on_failed_turn"],
                    )
                    # Keep the separately frozen cancellation check out of
                    # both the strict grade and the original follow-up score.
                    evidence = frozen / "guard/confirmation" / (key + ".json")
                    if evidence.is_file():
                        assert case["want"][1]["op"] == "cancel"
                        first, last = new["turns"]
                        assert not first["commits"] and not last["commits"]
                        confirmed = read(evidence)
                        answer_text = confirmed["answer"]
                        client.restart()
                        with activate():
                            final = checker.harness.Candidate.measure(
                                client, answer_text, False, new["session"], last["after"]
                            )
                        db_check = checker.database(new["runtime"], final)
                        assert db_check["ok"] and final["before"] == final["after"] and not final["commits"]
                        follow = grade(
                            {**case, "steps": [case["steps"][0], answer_text], "new_task": False},
                            [first, final],
                        )
                        row["confirmed_cancel"] = follow["correct"]
                        row["original_cancel"] = confirmed["strict"]["correct"]
                        record["cancel"] = {"turn": final, "check": db_check, "grade": follow}
                except checker.RejectReplay as exc:
                    row.update(status="wire_mismatch", reason=str(exc))
                    record = dict(row, matched=client.tape.results)
                    client.close()
                    client = None
                save(dest / "cases" / f"{key}.json", record)
                cases.append(row)
                print(key, row["status"], row.get("same_effects", row.get("reason")), flush=True)
        finally:
            if client:
                client.close()
    summary = {
        "n": len(cases),
        "run": run,
        "cases": cases,
        "verification_sha": GUARD,
        "matched": sum(r["status"] == "verified" for r in cases),
        "same": sum(r.get("same_effects", False) for r in cases),
        "changes": [
            r["id"]
            for r in cases
            if r.get("after") != r["before"] or r.get("after_with_answer") != r["before_with_answer"]
        ],
    }
    save(dest / "summary.json", summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "cases"}))


if __name__ == "__main__":
    compare()
