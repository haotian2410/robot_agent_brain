"""Replay V4.10 fixture bindings. Do not supply expected fields to the router."""

import os
import sys
from pathlib import Path
from unittest.mock import patch

import fastreg47 as prior
import service46
from paths46 import ROOT, lines, read, save
from policy411 import activate
from replay49 import Candidate


def main():
    last, archive = (Path(os.environ[k]) for k in ("LAST", "PRE"))
    dest = Path(os.environ["A"]) / os.environ.get("SUITE", "historical")
    dest.mkdir()
    entries = {r["key"]: r for r in read(last / "audit/fast.json")["all"]}
    sys.addaudithook(prior.allow_jev_only)
    results = []
    with patch.object(service46, "ROOT", dest), patch.object(prior, "OUT", dest):
        client = Candidate("v411", dest / "runtime")
        try:
            assert not client.lab.svc.config.execution_enabled
            for spec in lines(ROOT / "baselines/robot.jsonl"):
                expected = spec["modes"]["sim_truth"]["expected"]
                if not expected or expected.get("m") != "visual":
                    continue
                key = spec["id"]
                entry = prior.verified(last / entries["robot/" + key]["path"])
                raw = prior.verified(archive / entry["proof"])
                assert spec["text"] == raw["text"] == entry["text"]
                with activate():
                    run = prior.module(
                        client.engine,
                        raw["text"],
                        obs=raw["obs"],
                        arms=raw["arms"],
                        source=raw["source"],
                    )
                sig = run["signature"]
                p = sig.get("parameters") or {}
                old = entry["v49"]
                oldp = old["signature"]["parameters"] or {}
                row = {
                    "id": key,
                    "text": raw["text"],
                    "old": oldp,
                    "previous_errors": old.get("errors"),
                    "previous_accepted": old["accepted"],
                    "now": p,
                    "accepted": run["accepted"],
                    "reason": sig["reason"],
                    "expected": expected,
                    "wall_ms": run["wall_ms"],
                }
                if run["accepted"]:
                    preview = sig["robot_preview"]
                    op = preview["plan"]["skills"][0]
                    site = preview["commands"][0]["parameters"]["PlaceOn"]
                    row["correct"] = (
                        p.get("m") == "visual"
                        and not {"r", "layer"} & p.keys()
                        and op["relation"] == "visual_placement"
                        and op["description"] == raw["text"]
                        and all(p.get(k) == expected[k] for k in ("s", "d"))
                        and p.get("arm", "arm1") == expected.get("arm", "arm1")
                        and site == {"target": p["d"]}
                        and preview["requires_point"]
                        and not preview["dispatchable"]
                        and not preview["executed"]
                    )
                results.append(row)
                save(dest / (key + ".json"), run)
                print(key, row["reason"], row.get("correct"), p.get("m"), flush=True)
        finally:
            client.close()
    assert len(results) == 20
    save(dest / "results.json", results)


if __name__ == "__main__":
    main()
