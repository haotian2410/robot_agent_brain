"""Run the original regression suites with V4.10 in an isolated V4.9 lab.

A batch record's 'v49' key denotes the existing test harness's candidate slot.
The external experiment manifest identifies the exact code in that slot.
"""
import argparse
from pathlib import Path
import os
import sys
from unittest.mock import patch

from paths46 import BASE, digest, freeze
import policy49
import policy410


def run(kind, shard, count):
    directory = Path(__file__).resolve().parent
    dest = Path(os.environ["W"])
    code = {p.name: digest(p.read_bytes()) for p in sorted(directory.glob("*.py"))
            if not p.name.startswith(("test_", "grade", "report"))}
    lock = dest / "audit/policy410.json"
    if kind == "freeze":
        freeze(lock, code)
        return
    if not lock.exists():
        raise RuntimeError("Freeze code first")
    freeze(lock, code)
    with patch.object(policy49, "activate", policy410.activate):
        if kind == "fast":
            import fastreg49 as suite
            sys.addaudithook(suite.prior.allow_jev_only)
            cohort = list(suite.inputs())[shard::count]
            out = suite.OUT / str(shard)
            with patch.object(suite, "OUT", out), patch.object(suite.prior, "OUT", out):
                suite.replay(cohort)
            return
        import replay49
        from exact49 import reuse
        original = replay49.Candidate.dialogue

        def checked(client, row):
            # Unchanged requests use the archived transport, changes go live.
            with reuse(row["id"]):
                return original(client, row)

        with patch.object(replay49.Candidate, "dialogue", checked):
            replay49.run(kind, workers=count, shard=shard)


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("suite", choices=["freeze", "fast", "priority", "rest"])
    args.add_argument("shard", type=int, nargs="?", default=0)
    args.add_argument("workers", type=int, nargs="?", default=2)
    options = args.parse_args()
    run(options.suite, options.shard, options.workers)
