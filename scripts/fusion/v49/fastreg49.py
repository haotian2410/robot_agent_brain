"""Replay the complete V4.7 fast-only suite and its V4.8 safety subset.

Source v49/env.sh, then use --check-inputs for a read-only integrity check.
The live run allows JEV only. A rejected fast request stops before generation.
"""

import argparse
import json
import os
import sys
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from random import Random
from unittest.mock import patch

import fastreg47 as prior
from paths46 import BASE, ROOT, digest, freeze, lines, read

OUT = prior.OUT
REF = Path(os.environ["ORIG"]).resolve() / "fastreg"
SUBSET = Path(os.environ["PREV48"]).resolve() / "guard/fastreg"


def comparison_fields(result, bucket):
    keys = ["accepted", "signature"]
    if bucket == "edits":
        keys.extend(("status", "staged_writes", "idempotent"))
    return {k: result[k] for k in keys}


def compare(baseline, current):
    changed = prior.diff(baseline["signature"], current["signature"])
    return changed + [
        k for k in baseline if k != "signature" and baseline[k] != current[k]
    ]


def inputs():
    """Replay immutable evidence. No candidate IDs or gold labels go to the planner."""
    if (
        OUT.parent.parent != BASE / "var/fusion-v49"
        or OUT.is_symlink()
        or REF.parent.parent != BASE / "var/fusion-v47"
        or SUBSET.parent.parent.parent != BASE / "var/fusion-v48"
        or ROOT.parent != prior.PRE.parent
        or not ROOT.name.endswith("-cd49-r3")
    ):
        raise ValueError("use the V4.9 sandbox")
    for rel in prior.WEIGHTS + ["baselines/robot.jsonl"]:
        if (ROOT / rel).read_bytes() != (prior.PRE / rel).read_bytes():
            raise ValueError("reference drift: " + rel)
    assert read(REF / "summary.json")["counts"] == prior.SUITES
    overlap = read(SUBSET / "summary.json")["total_pairs"]
    assert overlap == 110
    robots = {c["id"]: c for c in lines(ROOT / "baselines/robot.jsonl")}
    for suite, count in prior.SUITES.items():
        bucket = suite if suite in {"robot", "probes"} else "edits"
        rows = read(prior.PRE / f"round3/audit/{suite}.json")
        if suite == "fresh":
            rows = [c for c in rows if c["group"] not in {"guards", "move_robot"}]
        assert len(rows) == count == len({c["id"] for c in rows})
        for c in rows:
            key = f"{suite}/{c['id']}"
            rel = f"records/{key}.json"
            archived = prior.verified(REF / rel)
            assert archived["key"] == key and archived["proof"] == c["new"]["proof"]
            src = (prior.PRE / archived["proof"]).resolve()
            if not src.is_relative_to(prior.PRE):
                raise ValueError("untrusted source")
            raw = prior.verified(src)
            robot = None
            if bucket == "edits":
                (raw,) = raw["turns"]
                assert not raw["result"].get("executed")
            elif bucket == "robot":
                robot = robots[c["id"]]
                assert robot["text"] == raw["text"]
                truth = robot["modes"]["sim_truth"]
                assert (truth["expected"], truth["arms"]) == (c["want"], raw["arms"])
            assert c["text"] == raw["text"] == archived["text"]
            v47 = comparison_fields(archived["v47"], bucket)
            v47["hit"] = archived["v47"]["hit"]
            v48 = None
            if (SUBSET / rel).exists():
                older = prior.verified(SUBSET / rel)
                assert older["key"] == key and older["text"] == raw["text"]
                assert older["proof"] == archived["proof"] and older["bucket"] == bucket
                v48 = comparison_fields(older["v48"], bucket)
                overlap -= 1
            yield key, bucket, c, raw, robot, v47, v48
    assert overlap == 0


def check_receipt(row, raw):
    run = row["v49"]
    assert run["trace"]["gate"]["embedding_calls"] == 1
    if row["bucket"] != "edits":
        preview = run["signature"]["robot_preview"]
        if preview:
            assert not preview["executed"] and not preview["dispatchable"]
        return
    receipt = read(OUT / run["receipt"])
    assert receipt["text"] == row["text"] and receipt["before"] == raw["before"]
    assert receipt["session"] == run["session"] and not receipt["model_calls"]
    assert not receipt["result"].get("executed") and run["idempotent"]
    assert read(OUT / run["published_scene"])["scene"] == receipt["after"]
    assert (
        prior.fast_signature(
            run["trace"],
            before=receipt["before"],
            after=receipt["after"],
            commits=receipt["commits"],
        )
        == run["signature"]
    )


def run_case(lab, engine, bucket, c, raw, robot):
    from policy49 import activate

    from robot_agent_brain.models.qwen_http import QwenHTTPProvider

    with (
        activate(),
        patch.object(
            QwenHTTPProvider, "_call_request", side_effect=AssertionError("model call")
        ) as generation,
    ):
        if bucket == "robot":
            result = prior.module(
                engine,
                raw["text"],
                obs=raw["obs"],
                arms=raw["arms"],
                source=raw["source"],
            )
        elif bucket == "probes":
            result = prior.module(engine, raw["text"], before=raw["before"])
        else:
            result = prior.edit(lab, engine, raw["text"], raw["before"])
        generation.assert_not_called()
    prior.assess(bucket, c, raw, robot, result)
    return result


def stats(rows):
    return {
        "n": len(rows),
        "signature_matches": sum(not row["pair_diff"] for row in rows),
        **{
            f"{tag}_{k}": sum(row[tag][k] for row in rows)
            for tag in ("v47", "v49")
            for k in ("accepted", "hit")
        },
        "v49_wall_ms": prior.quant([row["v49"]["wall_ms"] for row in rows]),
        "lanes": Counter(
            r["v49"]["signature"]["lane"] or r["v49"]["signature"]["gate"]["lane"]
            for r in rows
        ),
        "accepted_unverified_or_wrong": [
            r["key"] for r in rows if r["v49"]["accepted"] and not r["v49"]["hit"]
        ],
        "v48_overlap": sum(r["v48"] is not None for r in rows),
    }


def report(rows):
    counts = {
        b: stats([r for r in rows if r["bucket"] == b])
        for b in ("edits", "robot", "probes")
    }
    changes = {r["key"]: r["pair_diff"] for r in rows if r["pair_diff"]}
    subset = {r["key"]: r["subset_diff"] for r in rows if r["subset_diff"]}
    summary = {
        "reference": str(REF),
        "subset": str(SUBSET),
        "scope": "V4.7 and V4.8 archived results vs live V4.9. Fast only. No C+D, generation or dispatch.",
        "grading": "Private edit transactions, robot and boundary module previews. Only bootstrapped scene IDs normalized. A matching signature can be an existing failure.",
        "total_pairs": len(rows),
        "counts": counts,
        "pair_changes": len(changes),
        "differences": changes,
        "subset_changes": len(subset),
        "subset_differences": subset,
        "robot_eligible": stats(
            [r for r in rows if r["bucket"] == "robot" and r["eligible"]]
        ),
    }
    freeze(OUT / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return not changes and not subset


def replay(population):
    import service46
    from bench46 import existing, store, warm
    from fastedit_r3 import FastEdit
    from guard_r3 import LocalLab
    from lock_r3 import checked

    here = Path(__file__).resolve().parent
    sources = [Path(prior.__file__), Path(__file__)]
    for d in (here.parent / "v47", here.parent / "v48", here):
        sources.extend(
            p
            for p in sorted(d.glob("*.py"))
            if not p.name.startswith(("test_", "score", "replay", "cohort", "fastreg"))
        )
    code = {str(p.relative_to(BASE)): digest(p.read_bytes()) for p in sources}
    code["r3"] = checked()
    freeze(OUT / "code.json", code)
    rows = []
    Random(4906).shuffle(population)
    with ExitStack() as stack:
        work = OUT / "runtime"
        with patch.object(service46, "ROOT", OUT):
            lab = LocalLab(work)
        stack.callback(lab.close)
        assert not lab.svc.config.execution_enabled
        engine = FastEdit(lab.svc.app)
        stack.callback(engine.close)
        warm(engine, lab, work)
        for item in population:
            key, bucket, c, raw, robot, v47, v48 = item
            path = OUT / f"records/{key}.json"
            fpr = digest([code, item])
            if not existing(path, fpr):
                run = run_case(lab, engine, bucket, c, raw, robot)
                store(
                    path,
                    fpr,
                    {
                        "key": key,
                        "bucket": bucket,
                        "text": raw["text"],
                        "proof": c["new"]["proof"],
                        "eligible": c.get("eligible", True),
                        "v47": v47,
                        "v48": v48,
                        "v49": run,
                        "pair_diff": compare(v47, run),
                        "subset_diff": compare(v48, run) if v48 else None,
                    },
                )
            row = prior.verified(path)
            assert row["key"] == key
            check_receipt(row, raw)
            rows.append(row)
            if len(rows) % 50 == 0:
                print("compared", len(rows), len(population), flush=True)
    return report(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-inputs", action="store_true")
    args = parser.parse_args()
    sys.addaudithook(prior.allow_jev_only)
    cases = list(inputs())
    if args.check_inputs:
        print(
            Counter(item[1] for item in cases),
            "V4.8 subset",
            sum(item[-1] is not None for item in cases),
        )
    elif not replay(cases):
        raise SystemExit(1)
