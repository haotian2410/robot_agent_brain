"""V4.8 fast-only smoke test against recorded V4.7 signatures. Source v48/env.sh."""

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path
from random import Random
from unittest.mock import patch

import fastreg47 as prev
from paths46 import BASE, ROOT, digest, read, save

REFERENCE = Path(os.environ["ORIG"]).resolve() / "fastreg"
OUT = prev.OUT
SIZES = {"edits": 60, "robot": 30, "probes": 20}
SEED = 4806


def sample():
    """Choose cases by fixture labels alone, without examining previous outcomes."""
    if (
        OUT.parent.parent != BASE / "var/fusion-v48"
        or OUT.is_symlink()
        or REFERENCE.parent.parent != BASE / "var/fusion-v47"
        or ROOT.parent != prev.PRE.parent
        or not ROOT.name.endswith("-cd48-r3")
    ):
        raise ValueError("use the V4.8 sandbox")
    for rel in prev.WEIGHTS:
        if (ROOT / rel).read_bytes() != (prev.PRE / rel).read_bytes():
            raise ValueError("weights differ from frozen R3: " + rel)
    groups = {name: defaultdict(list) for name in SIZES}
    for suite, count in prev.SUITES.items():
        rows = read(prev.PRE / f"round3/audit/{suite}.json")
        if suite == "fresh":
            rows = [c for c in rows if c["group"] not in {"guards", "move_robot"}]
        assert len(rows) == count
        for c in rows:
            if suite == "robot":
                bucket, stratum = suite, c["category"]
            elif suite == "probes":
                bucket, stratum = suite, c["group"]
            else:
                bucket, stratum = "edits", c["want"]["operation"]
            groups[bucket][stratum].append((bucket, stratum, f"{suite}/{c['id']}"))

    rng = Random(SEED)
    order = []
    for bucket, size in SIZES.items():
        labels = sorted(groups[bucket])
        rng.shuffle(labels)
        for k in labels:
            rng.shuffle(groups[bucket][k])
        for i in range(size):
            order.append(groups[bucket][labels[i % len(labels)]].pop())
    rng.shuffle(order)
    assert len({key for _, _, key in order}) == sum(SIZES.values())
    for bucket, label, key in order:
        old = prev.verified(REFERENCE / f"records/{key}.json")
        assert old["key"] == key
        path = (prev.PRE / old["proof"]).resolve()
        if not path.is_relative_to(prev.PRE):
            raise ValueError("invalid fixture path")
        raw = prev.verified(path)
        if bucket == "edits":
            (raw,) = raw["turns"]
        assert raw["text"] == old["text"]
        yield bucket, label, old, raw


def report(rows):
    counts = {}
    for name, n in SIZES.items():
        group = [r for r in rows if r["bucket"] == name]
        assert len(group) == n
        counts[name] = {
            "n": n,
            "strata": Counter(r["stratum"] for r in group),
            "v47_accepted": sum(r["v47"]["accepted"] for r in group),
            "v48_accepted": sum(r["v48"]["accepted"] for r in group),
            "signature_matches": sum(not r["pair_diff"] for r in group),
            "v48_wall_ms": prev.quant([r["v48"]["wall_ms"] for r in group]),
        }
    changes = {r["key"]: r["pair_diff"] for r in rows if r["pair_diff"]}
    summary = {
        "reference": str(REFERENCE),
        "scope": "Functional smoke test only. Frozen V4.7 vs live V4.8, no C+D fallback.",
        "seed": SEED,
        "total_pairs": len(rows),
        "counts": counts,
        "pair_changes": len(changes),
        "unchanged_from_v47": not changes,
        "differences": changes,
    }
    save(OUT / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return not changes


def replay(cases):
    import service46
    from bench46 import existing, store, warm
    from fastedit_r3 import FastEdit
    from guard_r3 import LocalLab
    from policy48 import activate

    src = Path(__file__).resolve()
    version = digest(
        [
            digest(p.read_bytes())
            for p in (src, src.with_name("policy48.py"), Path(prev.__file__))
        ]
    )
    rows = []
    with ExitStack() as stack:
        work = OUT / "runtime"
        with patch.object(service46, "ROOT", OUT):
            lab = LocalLab(work)
        stack.callback(lab.close)
        assert not lab.svc.config.execution_enabled
        engine = FastEdit(lab.svc.app)
        stack.callback(engine.close)
        warm(engine, lab, work)
        for bucket, label, old, raw in cases:
            key = old["key"]
            path = OUT / f"records/{key}.json"
            fpr = digest([version, key, raw, old["v47"]])
            if not existing(path, fpr):
                with activate():
                    if bucket == "robot":
                        run = prev.module(
                            engine,
                            raw["text"],
                            obs=raw["obs"],
                            arms=raw["arms"],
                            source=raw["source"],
                        )
                    elif bucket == "probes":
                        run = prev.module(engine, raw["text"], before=raw["before"])
                    else:
                        run = prev.edit(lab, engine, raw["text"], raw["before"])
                if run["trace"].get("gate", {}).get("embedding_calls") != 1:
                    raise RuntimeError("missing JEV evidence " + key)
                fields = ["accepted", "signature"]
                if bucket == "edits":
                    fields += ["status", "staged_writes", "idempotent"]
                prior = {k: old["v47"][k] for k in fields}
                changes = prev.diff(prior["signature"], run["signature"])
                changes += [
                    k for k in fields if k != "signature" and prior[k] != run[k]
                ]
                store(
                    path,
                    fpr,
                    {
                        "key": key,
                        "bucket": bucket,
                        "stratum": label,
                        "text": raw["text"],
                        "proof": old["proof"],
                        "v47": prior,
                        "v48": run,
                        "pair_diff": changes,
                    },
                )
            rows.append(prev.verified(path))
            if len(rows) % 10 == 0:
                print("compared", len(rows), len(cases), flush=True)
    return report(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-inputs", action="store_true")
    cli = parser.parse_args()
    sys.addaudithook(prev.allow_jev_only)
    selected = list(sample())
    if cli.check_inputs:
        for name in SIZES:
            print(
                name,
                Counter(label for bucket, label, _, _ in selected if bucket == name),
            )
    elif not replay(selected):
        raise SystemExit(1)
