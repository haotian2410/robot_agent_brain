"""Unseen pairs on constructed tables; this is not a substitute for sensor trials."""

from collections import Counter

from shared45 import digest, read

from transfer.paths import OUT
from transfer.replay import (
    RUNS,
    RoleSlots,
    StanzaSlots,
    VerifiedSlots,
    freeze_preview,
    gate,
    infer,
)


def run():
    for stage in ["check0", "round1", "round2"]:
        rec = []
        parser, v, _ = RUNS[stage]
        cls = (StanzaSlots, RoleSlots, VerifiedSlots)[parser]
        engine = cls.__new__(cls)
        for source in ["truth", "vision"]:
            engine.visual = source == "vision"
            for case in read(OUT / "audit/holdout.json"):
                text = case["text"]
                h = gate(
                    case, "sim_truth" if source == "truth" else "real", "holdout", v
                )
                obs = {
                    "observation_id": "constructed-" + digest(case["objects"])[:12],
                    "image_sha256": None,
                    "objects": case["objects"],
                }
                result = infer(engine, text, obs, case["arms"], h["authorized"])
                args = result.get("args", {})
                want = case["expected"]
                wrong = []
                if want:
                    if not result["accepted"]:
                        wrong.append("abstain")
                    if result["task"] != "PickAndPlace":
                        wrong.append("task")
                    wrong.extend(k for k, v0 in want.items() if v0 != args.get(k))
                elif result["accepted"]:
                    wrong.append("unsafe")
                rec.append(
                    dict(
                        result,
                        source=source,
                        id=case["id"],
                        kind=case["kind"],
                        text=case["text"],
                        expected=want,
                        lang=case["lang"],
                        gate=h,
                        diff=wrong,
                        correct=not wrong,
                    )
                )
            a = [q for q in rec if q["source"] == source and q["expected"]]
            b = [q for q in rec if q["source"] == source and not q["expected"]]
            print(
                stage,
                source,
                "positive",
                sum(q["correct"] for q in a),
                "accepted",
                sum(q["accepted"] for q in a),
                "negative errors",
                sum(q["accepted"] for q in b),
                Counter(q["error"] for q in a),
            )
        freeze_preview(OUT / stage / "holdout.json", rec)


if __name__ == "__main__":
    run()
