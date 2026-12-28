"""Paired standalone V4.6 R3 / V4.7 fast-path regression (sim_truth only).

Run after sourcing v47/env.sh. No external endpoint except the JEV embedding
service. A declined attempt stops BEFORE C+D, so this cannot score fallback.
Use --check-inputs to verify the historical evidence without loading a model.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from contextlib import ExitStack, nullcontext
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from paths46 import BASE, ROOT, digest, lines, ms, read, save
from shared45 import quant

PRE = Path(os.environ["PRE"]).resolve()
OUT = Path(os.environ["W"]).resolve() / "fastreg"
SUITES = {
    "edits": 220,
    "fresh": 220,
    "supplement": 40,
    "spoken": 120,
    "robot": 150,
    "probes": 200,
}
TAGS = ("r3", "v47")
WEIGHTS = [
    "classification/domain-paired.npz",
    "round3/training/edit.npz",
    "baselines/heads/truth.npz",
]


def verified(p):
    packet = read(p)
    if digest(packet["record"]) != packet["sha"]:
        raise ValueError(f"checksum failed: {p}")
    return packet["record"]


def cases():
    if (
        PRE == ROOT
        or PRE.parent != ROOT.parent
        or not ROOT.name.endswith("-cd47-r3")
        or OUT.parent.parent != BASE / "var/fusion-v47"
        or OUT.is_symlink()
    ):
        raise ValueError("expected V4.7 sandbox and separate frozen V4.6 reference")
    for rel in WEIGHTS + ["baselines/robot.jsonl"]:
        if (ROOT / rel).read_bytes() != (PRE / rel).read_bytes():
            raise ValueError("not the R3 reference: " + rel)
    robots = {c["id"]: c for c in lines(PRE / "baselines/robot.jsonl")}
    for suite, n in SUITES.items():
        rows = read(PRE / f"round3/audit/{suite}.json")
        if suite == "fresh":
            rows = [c for c in rows if c["group"] not in {"guards", "move_robot"}]
        assert n == len(rows) == len({c["id"] for c in rows})
        for c in rows:
            path = (PRE / c["new"]["proof"]).resolve()
            if not path.is_relative_to(PRE):
                raise ValueError("invalid reference")
            raw = verified(path)
            robot = None
            if suite == "robot":
                robot = robots[c["id"]]
                assert (
                    raw["text"] == robot["text"]
                    and raw["arms"] == robot["modes"]["sim_truth"]["arms"]
                )
                assert c["want"] == robot["modes"]["sim_truth"]["expected"]
            elif suite != "probes":
                (raw,) = raw["turns"]
                assert not raw["result"].get("executed")
                assert raw["route"]["lane"] == c["new"]["lane"]
            assert raw["text"] == c["text"]
            yield suite, c, raw, robot


def fast_signature(trace, *, before=None, after=None, commits=None):
    """Include complete plans, object IDs, command dependencies and scene effects."""
    if after is not None and not before["objects"] and after["objects"]:
        # Independent bootstraps allocate a different top-level scene_id only.
        after = dict(after, scene_id=0)
    gate = trace.get("gate", {})
    result = {
        "gate": {
            k: gate.get(k)
            for k in ("domain", "lane", "operation", "reason", "authorized")
        },
        "scene_sha": digest(after) if after is not None else None,
        "commits": commits,
    }
    for k in (
        "lane",
        "operation",
        "reason",
        "binding",
        "plan",
        "slots",
        "focus",
        "added",
        "removed",
        "parameters",
        "robot_preview",
        "local_to_scene",
        "blocked_by_evidence",
    ):
        result[k] = trace.get(k)
    # JSON round-trip normalizes integer keys and tuples in live objects.
    return json.loads(json.dumps(result, allow_nan=False))


def archived(suite, raw):
    if suite == "robot":
        return fast_signature(raw["route"]["v46"])
    if suite == "probes":
        p = raw["new"]
        return fast_signature(p["trace"], before=raw["before"], after=p["doc"])
    fast = raw["route"]["lane"] == "edit"
    # A historical *full* plan may have committed; that result is out of scope.
    return fast_signature(
        raw["route"],
        before=raw["before"],
        after=raw["after"] if fast else raw["before"],
        commits=raw["commits"] if fast else 0,
    )


def edit(lab, engine, text, before):
    from guard_r3 import WithEvidence

    from robot_agent_brain.web.protocol import digest as scene_digest

    class OnlyFast(WithEvidence):
        def __call__(self, *args, **kwargs):
            proposal = super().__call__(*args, **kwargs)
            if proposal is None:
                # Let the real service close this private transaction without
                # invoking the generation provider or losing the refusal reason.
                raise ValueError("context_fastreg_declined")
            return proposal

    lab.start(before)
    hook = OnlyFast(lab, engine)
    start = perf_counter()
    event = lab.turn(text, hook=hook, retry=True)
    wall = ms(start)
    trace = hook.trace
    assert trace["attempts"] == 1 and event["fresh"] and event["before"] == before
    assert not event["model_calls"] and not event["result"].get("executed")
    assert not lab.world.trajectories and event["commits"] in (0, 1)
    assert event["after"] == read(lab.current)["scene"]
    if event["commits"]:
        (receipt,) = event["result"]["commitReceipts"]
        assert receipt["sceneDigest"] == scene_digest(event["after"])
    else:
        assert event["before"] == event["after"]
    duplicate = lab.turn(text, request_id=event["request"])
    assert duplicate["idempotent_replay"] and not duplicate["commits"]
    assert duplicate["result"] == event["result"]
    lab.svc.app.sessions.pop(lab.sid, None)
    sig = fast_signature(
        trace, before=before, after=event["after"], commits=event["commits"]
    )
    return {
        "signature": sig,
        "trace": trace,
        "wall_ms": wall,
        "semantic_ms": trace.get("semantic_ms"),
        "receipt": str(
            lab.current.parent.relative_to(OUT)
            / "requests"
            / digest(event["request"])
            / "receipt.json"
        ),
        "published_scene": str(lab.current.relative_to(OUT)),
        "idempotent": True,
        "session": event["session"],
        "status": (event["result"].get("error") or {}).get("code")
        or event["result"].get("outcome"),
        "actual_scene_id": event["after"]["scene_id"],
        "staged_writes": event["staged_writes"],
        "accepted": trace["lane"] == "edit" and event["commits"] == 1,
    }


def module(engine, text, *, before=None, obs=None, arms=None, source=None):
    from bench46 import candidate
    from boundary_probes import apply

    start = perf_counter()
    tr = {}
    gate, tokens = engine.parse(text, tr)
    if obs is not None:
        result = candidate(engine, gate, tokens, obs, arms, text, source)
        doc = None
    else:
        pair = apply(engine, gate, tokens, before, text)
        result, doc = pair["trace"], pair["doc"]
    wall = ms(start)
    preview = result.get("robot_preview")
    if preview:
        assert not preview["dispatchable"] and not preview["executed"]
    return {
        "signature": fast_signature(result, before=before, after=doc),
        "trace": result,
        "ud": tr["ud"],
        "stanza_ms": tr["stanza_ms"],
        "wall_ms": wall,
        "semantic_ms": round(tr["semantic_ms"] + result["semantic_ms"], 3),
        "accepted": bool(preview or result.get("lane") == "edit"),
    }


def assess(suite, c, raw, robot, run):
    sig = run["signature"]
    expected = archived(suite, raw)
    delta = [k for k in expected if expected[k] != sig[k]]
    run.update(reference_diff=delta)
    if suite == "robot":
        from protocol45 import grade

        err, _ = grade(
            robot, "sim_truth", raw["obs"], sig["parameters"], sig["gate"]["authorized"]
        )
        run["errors"] = err
        run["hit"] = run["accepted"] and c["eligible"] and not err
    else:
        # Reuse the independent R3 judgment ONLY on exact matching output.
        # Unknown changed effects are retained for manual review, never passed.
        run["hit"] = run["accepted"] and c["new"]["hit"] and not delta


def diff(a, b):
    return [k for k in a if a[k] != b[k]]


def summarize(rows):
    def stats(tag):
        active = [r[tag] for r in rows]
        accepted = [x for x in active if x["accepted"]]
        return {
            "n": len(rows),
            "accepted": len(accepted),
            "hits": sum(x["hit"] for x in active),
            "lanes": Counter(
                x["signature"]["lane"] or x["signature"]["gate"]["lane"] for x in active
            ),
            "accepted_unverified_or_wrong": [
                r["key"] for r in rows if r[tag]["accepted"] and not r[tag]["hit"]
            ],
            "authorization_blocks": [
                r["key"]
                for r in rows
                if r[tag]["signature"]["reason"] == "context_write_not_authorized"
            ],
            "semantic_ms": quant(
                [x["semantic_ms"] for x in active if x["semantic_ms"] is not None]
            ),
            "wall_ms": quant([x["wall_ms"] for x in active]),
            "accepted_ms": quant([x["wall_ms"] for x in accepted]),
            "reference_diff": {
                r["key"]: r[tag]["reference_diff"]
                for r in rows
                if r[tag]["reference_diff"]
            },
        }

    return {
        **{tag: stats(tag) for tag in TAGS},
        "pair_diff": {r["key"]: r["pair_diff"] for r in rows if r["pair_diff"]},
        "changed_eligibility": [
            r["key"] for r in rows if r["r3"]["accepted"] != r["v47"]["accepted"]
        ],
    }


def allow_jev_only(event, args):
    if event == "socket.connect" and args[1] != ("127.0.0.1", 8160):
        raise PermissionError(
            "fast regression blocked network endpoint " + str(args[1])
        )


def replay():
    from random import Random

    import service46
    from bench46 import existing, store, warm
    from fastedit_r3 import FastEdit
    from guard_r3 import LocalLab
    from policy47 import activate

    source = Path(__file__).resolve()
    run_id = digest(
        [digest(p.read_bytes()) for p in (source, source.with_name("policy47.py"))]
    )
    population = list(cases())
    Random(4706).shuffle(population)
    out = []
    with ExitStack() as stack:
        engines = {}
        for tag in TAGS:
            work = OUT / "runtime" / tag
            # Restrict service46's constructor guard to this sibling experiment.
            # All model files remain under the frozen copy in F.
            with patch.object(service46, "ROOT", OUT):
                lab = LocalLab(work)
            stack.callback(lab.close)
            assert not lab.svc.config.execution_enabled
            engine = FastEdit(lab.svc.app)
            stack.callback(engine.close)
            warm(engine, lab, work)
            engines[tag] = lab, engine
        for i, (suite, c, raw, robot) in enumerate(population):
            key = f"{suite}/{c['id']}"
            path = OUT / "records" / f"{key}.json"
            fpr = digest([run_id, key, c, raw, robot])
            if not existing(path, fpr):
                row = {
                    "key": key,
                    "text": c["text"],
                    "eligible": c.get("eligible", True),
                    "proof": c["new"]["proof"],
                }
                for tag in TAGS if i % 2 == 0 else reversed(TAGS):
                    lab, engine = engines[tag]
                    with activate() if tag == "v47" else nullcontext():
                        if suite == "robot":
                            run = module(
                                engine,
                                raw["text"],
                                obs=raw["obs"],
                                arms=raw["arms"],
                                source=raw["source"],
                            )
                        elif suite == "probes":
                            run = module(engine, raw["text"], before=raw["before"])
                        else:
                            run = edit(lab, engine, raw["text"], raw["before"])
                    if run["trace"].get("gate", {}).get("embedding_calls") != 1:
                        raise RuntimeError(
                            f"JEV missing for {tag}/{key}: {run['trace'].get('detail')}"
                        )
                    assess(suite, c, raw, robot, run)
                    row[tag] = run
                row["pair_diff"] = diff(row["r3"]["signature"], row["v47"]["signature"])
                store(path, fpr, row)
            out.append(verified(path))
            if (i + 1) % 50 == 0:
                print("paired", i + 1, len(population), flush=True)
    edits = [r for r in out if r["key"].split("/")[0] not in ("robot", "probes")]
    robots = [r for r in out if r["key"].startswith("robot/")]
    boundary = [r for r in out if r["key"].startswith("probes/")]
    summary = {
        "run_id": run_id,
        "archive": str(PRE),
        "counts": SUITES,
        "total_pairs": len(out),
        "protocol": "Independent AB/BA, live JEV :8160 + Stanza. No C+D fallback. Local edit receipts, module-only robot/boundary.",
        "grading": "R3 archived exact match for accepted edits/probes, protocol45.grade for robots. Only generated top-level scene IDs normalized.",
        "edits": summarize(edits),
        "robots_all": summarize(robots),
        "robots_eligible": summarize([r for r in robots if r["eligible"]]),
        "boundary": summarize(boundary),
        "pair_changes": sum(bool(r["pair_diff"]) for r in out),
        "unchanged_from_r3": all(
            not r[t]["reference_diff"] and not r["pair_diff"] for r in out for t in TAGS
        ),
    }
    save(OUT / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check-inputs", action="store_true")
    if ap.parse_args().check_inputs:
        print(Counter(s for s, c, r, robot in cases()))
    else:
        sys.addaudithook(allow_jev_only)
        replay()
