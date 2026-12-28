"""Verify equivalence of the running code to the measured decisions without any new inference."""

from __future__ import annotations

import json

from shared45 import read, save

from grounding.local import LocalVerifier
from grounding.replay import ROOT, evaluate_case
from grounding.results import cases, key, records


def no_model(_payload):
    raise AssertionError("a new call would invalidate this comparison")


def main():
    verifier = LocalVerifier(ROOT / "proof/local", call=no_model)
    regions = {key(r): r for r in read(ROOT / "audit/scope/special.json")}
    compared = 0
    fields = (
        "accepted",
        "error",
        "correct",
        "task",
        "args",
        "preview",
        "diff",
        "status",
        "obs_id",
        "sha",
    )
    for p in sorted((ROOT / "replay/final").glob("*.json")):
        for base in records("final", p.stem):
            ref = regions.get(key(base), base)
            out = evaluate_case(
                "final", cases(p.stem)[base["id"]], base["mode"], p.stem, verifier
            )
            row = json.loads(json.dumps(out, allow_nan=False))
            for k in fields:
                assert row.get(k) == ref.get(k), (key(ref), k)
            assert row.get("trace", {}).get("local", {}).get("key") == ref.get(
                "trace", {}
            ).get("local", {}).get("key")
            compared += 1
    assert len(regions) == 60 and compared == 1616
    stats = {
        "total": compared,
        "region": len(regions),
        "changed_outcomes": 0,
        "new_model_calls": 0,
        "checked": list(fields),
    }
    save(ROOT / "regression/confirmation.json", stats)
    print("PASS", stats)


if __name__ == "__main__":
    main()
