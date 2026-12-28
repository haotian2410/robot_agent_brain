"""Post-freeze compatibility regression. Does not replace the initial score.

Use the same photos, first-pass VLM tables and Stanza features for the parameter
replay. The independent comparison calls both versions on every region request
with fresh state. A point is compared with the withheld region only after preview.
"""

import json
import random
import sys
from pathlib import Path

import cv2
from protocol45 import contains
from shared45 import MODES, freeze, quant, read
from transfer.lexical import VerifiedSlots

from grounding.field import ORDERS, Before, Candidate, probe
from grounding.local import LocalVerifier
from grounding.replay import ROOT, evaluate_case, frame_for
from grounding.results import cases, counts, include, records
from grounding.runner import _BoundSlots

RUN = "scope" if "--scope" in sys.argv else "regions"
OUTPUT = ROOT / "audit" / RUN


def field():
    Before.parser = VerifiedSlots()
    Candidate.parser = _BoundSlots()
    for engine in (Before.parser, Candidate.parser):
        for phrase in ("Locate one position.", "确定区域。"):
            engine.parse(phrase)
    batch = [
        (cases("eval")[r["id"]], r["mode"])
        for r in records("final", "eval")
        if include(r, "special")
    ]
    rng = random.Random(7002)
    rng.shuffle(batch)
    previews = []
    for i, (case, mode) in enumerate(batch):
        obs = frame_for(case, mode, "eval")
        for arm in rng.sample(ORDERS, len(ORDERS)):
            row = probe(arm, RUN, case, mode, obs)
            path = Path(row["proof"]) / "point/manifest.json"
            manifest = read(path) if path.is_file() else {}
            xy = manifest["point"]["point_xy"] if manifest.get("valid") else None
            box = case["modes"][mode]["region"]
            hit = bool(row["correct"] and xy and contains(box, xy))
            previews.append(dict(row, xy=xy, expected_region=box, region_hit=hit))
        if i % 10 == 0:
            print(i + 1, len(batch), flush=True)
    freeze(OUTPUT / "independent.json", previews)
    return previews


def replay():
    verifier = LocalVerifier(ROOT / "proof/local")
    replayed, n = [], 0
    for item in sorted((ROOT / "replay/final").glob("*.json")):
        sp = item.stem
        previous = records("final", sp)
        for old in previous:
            mode = old["mode"]
            case = cases(sp)[old["id"]]
            row = evaluate_case("final", case, mode, sp, verifier)
            # Compare emitted JSON, including integer keys in predicted locations.
            row = json.loads(json.dumps(row, ensure_ascii=False, allow_nan=False))
            assert not row.get("trace", {}).get("local", {}).get("error")
            n += 1
            if sp == "eval" and include(row, "special"):
                replayed.append(row)
            else:
                for k in (
                    "accepted",
                    "error",
                    "correct",
                    "task",
                    "args",
                    "preview",
                    "diff",
                    "status",
                ):
                    assert row.get(k) == old.get(k), (sp, mode, row["id"], k)
        print(sp, len(previous), flush=True)
    freeze(OUTPUT / "special.json", replayed)
    freeze(
        OUTPUT / "replay.json",
        {
            "cases": n,
            "regions": len(replayed),
            "unchanged_outside_region": n - len(replayed),
        },
    )
    return replayed


def summary():
    result = read(OUTPUT / "replay.json")
    result["by_mode"] = {}
    replayed = read(OUTPUT / "special.json")
    field_rows = read(OUTPUT / "independent.json")
    for mode in MODES:
        a = [x for x in replayed if x["mode"] == mode]
        b = [
            x
            for x in records("final", "eval")
            if x["mode"] == mode and include(x, "special")
        ]
        assert len(a) == len(b) == 20
        changed = [
            new["id"]
            for old, new in zip(b, a, strict=True)
            if old["accepted"] != new["accepted"]
        ]
        result["by_mode"][mode] = d = {
            "old_r3": counts(b),
            "updated": counts(a),
            "changed": changed,
        }
        for stage in ORDERS:
            loop = [x for x in field_rows if x["mode"] == mode and x["stage"] == stage]
            assert len(loop) == 20
            d[stage] = dict(
                **counts(loop),
                region_hits=sum(r["region_hit"] for r in loop),
                wall=quant([r["ms"] for r in loop]),
            )
        print(mode, d, flush=True)
    freeze(OUTPUT / "summary.json", result)


if __name__ == "__main__":
    cv2.setNumThreads(1)
    if "field" in sys.argv:
        field()
    if "replay" in sys.argv:
        replay()
    if "summary" in sys.argv:
        summary()
