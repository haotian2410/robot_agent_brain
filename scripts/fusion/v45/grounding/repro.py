"""Diagnostic only: compare local-vision prompt reuse on the same serialized requests.

Do not change any decisions or scores in the frozen comparison. Serial runs shuffle
the ordering of panels every time. The per-observation application cache is empty
at the start of every pass; identical logical requests share one inference per pass.
"""

import random
from collections import Counter

from shared45 import freeze, quant, read

from grounding.local import LocalVerifier
from grounding.replay import CATEGORIES, ROOT, data, evaluate_case, freeze_records


def main():
    root = ROOT / "audit/repro"
    positives = [
        r
        for r in read(ROOT / "replay/final/eval.json")
        if r["category"] in CATEGORIES
        and r.get("trace", {}).get("local", {}).get("inference_ms") is not None
    ]
    cases = {r["id"]: r for r in data("eval")}
    out = {}
    for rep in range(3):
        ordered = sorted(positives, key=lambda r: (r["mode"], r["id"]))
        random.Random(rep + 778).shuffle(ordered)
        for mode in ("default", "fresh") if rep % 2 == 0 else ("fresh", "default"):

            def callback(x, mode=mode):
                y = dict(x, cache_prompt=False) if mode == "fresh" else x
                return LocalVerifier.http(y)

            folder = root / mode / str(rep)
            verifier = LocalVerifier(folder, call=callback)
            responses = []
            for base in ordered:
                entry = evaluate_case(
                    "final", cases[base["id"]], base["mode"], "eval", verifier
                )
                key = entry["trace"]["local"]["key"]
                q = read(folder / key / "query.json")
                assert q == read(ROOT / "proof/local" / key / "query.json")
                assert not entry["trace"]["local"].get("error")
                responses.append(entry)
            freeze_records(folder / "scored.json", responses)
            unique = {
                r["trace"]["local"]["key"]: r["trace"]["local"]["inference_ms"]
                for r in responses
            }
            out.setdefault(mode, []).append(
                {
                    "correct": sum(r["correct"] for r in responses),
                    "accepted": sum(r["accepted"] for r in responses),
                    "ms": quant(list(unique.values())),
                    "compared": len(responses),
                    "passed": [
                        r["mode"] + "/" + r["id"] for r in responses if r["correct"]
                    ],
                    "issues": dict(
                        Counter(r["error"] for r in responses if not r["correct"])
                    ),
                    "requests": len(unique),
                }
            )
            print(rep, mode, out[mode][-1]["correct"], out[mode][-1]["ms"], flush=True)
    freeze(root / "index.json", out)


if __name__ == "__main__":
    main()
