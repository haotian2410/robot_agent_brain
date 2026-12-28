"""Re-run only the local decisions with independent storage, never select the best response."""

import sys

from protocol45 import grade
from shared45 import freeze, read

from grounding.local import LocalVerifier
from grounding.replay import (
    CATEGORIES,
    ROOT,
    data,
    evaluate_case,
    frame_for,
    register_frame,
)


def check():
    extra = sys.argv[1:] == ["--external"]
    out = []
    cold = {
        (r["split"], r["mode"], r["id"]): r
        for r in read(
            ROOT
            / (
                "performance/external/interleaved-0.json"
                if extra
                else "performance/interleaved-0.json"
            )
        )
        if r["stage"] == "final"
    }
    for split in ("external",) if extra else ("eval", "sim", "real", "blind"):
        cases = {c["id"]: c for c in data(split)}
        for row in read(ROOT / "replay/final" / (split + ".json")):
            if row["category"] not in CATEGORIES or not row.get("trace", {}).get(
                "local"
            ):
                continue
            m, k = row["mode"], row["id"]
            c = cases[k]
            timed = cold[split, m, k]
            again = evaluate_case(
                "final",
                c,
                m,
                split,
                LocalVerifier(ROOT / "performance/independent" / m / k),
            )
            obs = register_frame(frame_for(c, m, split))
            diff, decoded = grade(c, m, obs, timed["args"], timed["task"])
            assert not again.get("additions") and not row.get("additions")
            trials = []
            for p in (
                row,
                dict(
                    timed,
                    correct=timed["status"] == "proposal" and not diff,
                    accepted=timed["status"] == "proposal",
                    decoded=decoded,
                    diff=diff,
                    trace={"local": timed["local"]},
                ),
                again,
            ):
                trial = {
                    field: p.get(field)
                    for field in (
                        "task",
                        "status",
                        "correct",
                        "accepted",
                        "args",
                        "diff",
                        "decoded",
                    )
                }
                local = p["trace"]["local"]
                assert local["key"] == row["trace"]["local"]["key"] and not local.get(
                    "error"
                )
                trial.update(
                    key=local["key"],
                    inference_ms=local.get("inference_ms"),
                    matches=local.get("matches"),
                    unsure=local.get("unsure"),
                )
                trials.append(trial)
            same = all(t["args"] == trials[0]["args"] for t in trials)
            consistent = all(
                (t["status"], t["args"] if t["accepted"] else None)
                == (
                    trials[0]["status"],
                    trials[0]["args"] if trials[0]["accepted"] else None,
                )
                for t in trials
            )
            out.append(
                {
                    "split": split,
                    "mode": m,
                    "id": k,
                    "text": c["text"],
                    "trials": trials,
                    "same": same,
                    "consistent": consistent,
                }
            )
            if not consistent or len(out) % 10 == 0:
                print(len(out), k, [t["correct"] for t in trials], flush=True)
    freeze(
        ROOT
        / ("comparison/stability-extra.json" if extra else "comparison/stability.json"),
        out,
    )
    print("unstable", sum(not r["consistent"] for r in out), "of", len(out))


if __name__ == "__main__":
    check()
