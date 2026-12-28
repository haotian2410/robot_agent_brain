"""Offline stress tests independent of the RGB matrix. Never call a controller.

A candidate surviving argument checks is counted even before the compiler.
These historical tabular tests deliberately have no images. A missing or
ambiguous noun by itself is reviewable, so only independent non-command,
non-single and interaction cases enter this stress test.
"""

import sys
from collections import Counter
from copy import copy

from heads45 import key, vector
from shared45 import digest, freeze, read
from stanza_slots import StanzaSlots

from grounding.fast.data import HISTORY, OUT
from grounding.fast.policy import SingleBranch
from grounding.fast.slots import CameraSlots, TruthSlots
from grounding.workspace import ROOT


def audit(tag):
    catalog = read(ROOT / "classification/balanced/training.json")
    seen = {key(s) for s in (catalog["domain"].keys() | catalog["task"].keys())}
    examples = []
    for file in [HISTORY / "probes/challenge.json", OUT / "audit/holdout.json"]:
        for case in read(file):
            if (
                case["expected"] is None
                and case["kind"] not in ("absent", "ambiguous", "unknown")
                and key(case["text"]) not in seen
            ):
                examples.append(dict(case, group=file.stem))
    assert len({key(c["text"]) for c in examples}) == len(examples)
    branch = SingleBranch()
    parser = StanzaSlots()
    try:
        for vision, sl in [(False, TruthSlots), (True, CameraSlots)]:
            engine = sl.__new__(sl)
            engine.parsers = parser.parsers
            outcomes = []
            for start in range(0, len(examples), 12):
                group = examples[start : start + 12]
                vals = vector(branch.client, vision, [c["text"] for c in group])
                for ix, c in enumerate(group):
                    g = branch.decode(vals[ix : ix + 1], c["text"], vision)
                    entry = dict(
                        id=c["id"],
                        group=c["group"],
                        text=c["text"],
                        kind=c["kind"],
                        gate=g,
                        passed=[],
                    )
                    if g["authorized"] != "standard":
                        tests = {"table": c["objects"]}
                        if vision:
                            tests["no_match"] = []
                            for i in range(len(c["objects"])):
                                tests[f"only_{i + 1}"] = c["objects"][i : i + 1]
                        for scenario, table in tests.items():
                            if any(o["id"] <= 0 for o in table):
                                raise ValueError("invalid_id")
                            view = {"objects": table, "observation_id": digest(table)}
                            eng = copy(engine).configure(
                                vision, view if vision else None
                            )
                            args = eng.fill(
                                g["authorized"], c["text"], table, c["arms"]
                            )
                            if args.get("status") != "fallback":
                                entry["passed"].append(
                                    dict(scenario=scenario, args=args, trace=eng.trace)
                                )
                    outcomes.append(entry)
            dst = "camera" if vision else "truth"
            freeze(ROOT / "regression" / tag / (dst + "-stress.json"), outcomes)
            errors = [c for c in outcomes if c["passed"]]
            print(
                dst,
                len(outcomes),
                sum(c["gate"]["authorized"] != "standard" for c in outcomes),
                len(errors),
                Counter(c["kind"] for c in errors),
                [c["text"] for c in errors[:12]],
                flush=True,
            )
    finally:
        branch.client.close()


if __name__ == "__main__":
    audit(sys.argv[1])
