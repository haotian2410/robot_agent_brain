"""Integrity checks on source texts, read-only inputs and projections."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import unicodedata

from judge46 import load
from lock_r3 import R3, checked, dataset
from paths46 import B, C, ROOT, lines, read, digest, save
from robot_agent_brain.web.protocol import digest as scene_digest

DATA = R3 / "audit"


def normalize(s):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s).casefold())


def training():
    inputs = {
        "robot": read(B / "heads/training.json")["task"],
        "domain": set(read(C / "training.json")["domain"])
        | set(read(C / "domain_extra.json")),
        "old": read(ROOT / "round2/training/labels.json"),
        "new": read(R3 / "training/labels.json"),
    }
    return {key: set(map(normalize, subset)) for key, subset in inputs.items()}


def overlap():
    checked()
    sets = training()
    choices = {
        "history": lines(ROOT / "inputs/history.jsonl"),
        "robot": lines(B / "robot.jsonl"),
        "edits": lines(ROOT / "inputs/edits.jsonl"),
        "fresh": lines(ROOT / "round2/holdout.jsonl"),
        "supplement": lines(ROOT / "round2/supplement.jsonl"),
        "spoken": dataset("spoken"),
        "cautions": dataset("cautions"),
        "transitions": dataset("transitions"),
    }
    old = set()
    results = {}
    for group, rows in choices.items():
        texts = {normalize(s) for r in rows for s in r.get("steps", [r["text"]])}
        counts = {key: len(texts & phrases) for key, phrases in sets.items()}
        results[group] = {
            "n": len(rows),
            "different_text": len(texts),
            "in_training": counts,
            "prior": len(texts & old),
            "other_holdout_overlap_examples": sorted(texts & old)[:8],
        }
        old.update(texts)
    print("Text intersections", results["spoken"])
    assert (
        sum(results["spoken"]["in_training"].values()) + results["spoken"]["prior"] == 0
    )
    save(DATA / "disjointness.json", results)


def operator_integrity():
    checked()
    data = read(DATA / "fresh.json")
    negatives = []
    arm = []
    for x in data:
        if x["group"] == "move_robot":
            assert all(
                x[k]["correct"] and x[k]["published"] == 0 for k in ("old", "new")
            )
            assert x["old"]["detail"]["commands"] == x["new"]["detail"]["commands"]
            arm.append(x["id"])
        if x["group"] == "guards":
            assert all(x[k]["lane"] == "full" for k in ("old", "new"))
            q = dict(id=x["id"], text=x["text"])
            for k in ("old", "new"):
                v = x[k]
                (e,) = load(ROOT / v["proof"])["turns"]
                q[k] = dict(
                    status=v["status"],
                    released=e["commits"],
                    attempt=e["staged_writes"],
                    aborted=e["aborted"],
                    reply=v["response"],
                    proof=v["proof"],
                )
            negatives.append(q)
    assert len(arm) == 10 and len(negatives) == 30
    save(DATA / "scope.json", dict(same_robot_commands=arm, protected=negatives))


def inspect_movement():
    """Verify stability against independent snapshots, including motion under changed IDs."""
    checked()
    hits = Counter()
    results = []
    for suite in ["fresh", "spoken", "contrast", "transitions"]:
        for x in read(DATA / f"{suite}.json"):
            if x["want"].get("operation") != "move" and suite != "transitions":
                continue
            record = load(ROOT / x["new"]["proof"])
            ev = record["turns"][0]
            motion = ev["route"]
            if motion["lane"] != "edit":
                continue
            assert ev["commits"] == 1
            assert motion["operation"] == "move"
            (receipt,) = ev["result"]["commitReceipts"]
            assert receipt["sceneDigest"] == scene_digest(ev["after"])
            (op,) = motion["plan"]["operations"]
            assert op["operation"] in ("move_relative", "translate")
            before = {o["object_id_in_scene"]: o for o in ev["before"]["objects"]}
            after = {o["object_id_in_scene"]: o for o in ev["after"]["objects"]}
            assert before.keys() == after.keys()
            who = (x["want"].get("first") or x["want"])["object_id"]
            assert motion["binding"]["target"] == who
            assert all(before[i] == after[i] for i in before if i != who)
            assert ev["before"]["scene_version"] + 1 == ev["after"]["scene_version"]
            assert not ev["model_calls"]
            assert motion["gate"]["embedding_calls"] == 1
            hits[op["operation"]] += 1
            results.append(
                dict(
                    suite=suite,
                    id=x["id"],
                    scene=ev["before"]["scene_id"],
                    moved=who,
                    action=op["operation"],
                    proof=x["new"]["proof"],
                    position_evidence=motion.get("placement_evidence"),
                    plan_hash=digest(motion["plan"]),
                    before=scene_digest(ev["before"]),
                    after=receipt["sceneDigest"],
                )
            )
    print("Checked movement receipts", hits)
    save(DATA / "moved.json", dict(actions=hits, records=results))


def inspect_legacy_moves():
    """Policy-shifted robot cases have compact V4.5 observations only.
    Recheck the editor's role acceptance without inventing a complete Scene.
    """
    from judge46 import Judge
    from roles_r3 import Ledger, Abstain
    from fastedit_r3 import FastEdit
    from stanza_slots import Token
    from robot_agent_brain.web.protocol import validate_web_scene

    judge = Judge()
    engine = FastEdit(judge.lab.svc.app)
    evidence = []
    try:
        for case in read(DATA / "robot.json"):
            if case["eligible"]:
                continue
            packed = load(ROOT / case["new"]["proof"])
            route = packed["route"]
            target = route["gate"]
            assert target["domain"] == "scene_edit"
            assert not route["v46"].get("robot_preview") and not packed["commits"]
            proof = dict(
                id=case["id"],
                text=case["text"],
                domain=target["domain"],
                head=target["operation"],
                robot_preview=False,
                scene=packed["source"],
            )
            try:
                validate_web_scene(read(Path(packed["source"])))
            except ValueError as exc:
                proof.update(editor_fixture_ready=False, scene_error=str(exc))
            else:
                proof.update(editor_fixture_ready=True)
            if target["operation"]:
                tr = {}
                try:
                    slots = Ledger(case["text"], engine.names, tr).slots(
                        target["operation"], [Token(**x) for x in route["ud"]["tokens"]]
                    )
                    proof["slots"] = slots.public()
                except Abstain as exc:
                    proof["abstained"] = str(exc)
            evidence.append(proof)
    finally:
        engine.close()
        judge.close()
    assert len(evidence) == 4
    print(
        "Editorial classification only",
        [(e["id"], e.get("abstained")) for e in evidence],
    )
    save(DATA / "legacy-displacement.json", evidence)


if __name__ == "__main__":
    import sys

    overlap()
    if "--inputs" not in sys.argv:
        operator_integrity()
        inspect_movement()
        inspect_legacy_moves()
