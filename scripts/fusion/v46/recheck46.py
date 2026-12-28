"""Rerun the locked 220 inputs through the post-freeze publication control."""

from collections import Counter
import sys

from guarded46 import GuardedLab
from bench46 import warm
from check_transaction46 import run_single
from runtime46 import Engine
from judge46 import Judge, load
from paths46 import ROOT, read, lines, save
from review46 import issue, reads
from seal46 import check

OUT = ROOT / "publication/guarded"


def verify(partial=False):
    judge = Judge()
    rows = []
    try:
        for sample in lines(ROOT / "inputs/edits.jsonl"):
            tag = sample["id"]
            path = OUT / "records" / (tag + ".json")
            if partial and not path.exists():
                continue
            result = load(path)
            first = load(ROOT / "primary/edits/records" / (tag + ".json"))
            assert result["before"] == first["before"] and result["text"] == first["text"]
            assert result["retry_checked"] and result["idempotent_check"]
            assert result["commits"] <= 1 and not result["result"].get("executed")
            assert read(ROOT / result["public_file"])["scene"] == result["after"]
            score = judge.compare(result["before"], result["after"], sample["want"], result)
            tr = result["route"]
            variants = tr.get("unresolved_variants") or []
            no_change = not result["commits"] and result["before"] == result["after"]
            if variants:
                assert no_change and len(variants) >= 2
            if tr["lane"] == "edit":
                assert not result["model_calls"] and tr["plan"] == first["route"]["plan"]
                assert result["after"]["objects"] == first["after"]["objects"]
            rows.append(
                dict(
                    id=tag,
                    text=result["text"],
                    lane=tr["lane"],
                    initial=issue(first),
                    status=issue(result),
                    variants=variants,
                    receipt=result["commits"],
                    correct=score["correct"],
                    incorrect_change=not no_change and not score["correct"],
                    unchanged=no_change,
                    gen=len(reads(result)),
                    reply=result["result"].get("reply"),
                    proof=str(path.relative_to(ROOT)),
                )
            )
    finally:
        judge.close()
    return rows


def metrics(rows):
    return dict(
        total=len(rows),
        correct=sum(r["correct"] for r in rows),
        accepted=sum(r["lane"] == "edit" for r in rows),
        fast_correct=sum(r["correct"] and r["lane"] == "edit" for r in rows),
        errors=[r["id"] for r in rows if r["incorrect_change"]],
        asked=[r["id"] for r in rows if r["variants"]],
        unchanged=sum(r["unchanged"] for r in rows),
        outcomes=dict(Counter(r["status"] for r in rows)),
    )


def run(part=None):
    check()
    work = OUT / "scratch"
    lab = GuardedLab(work)
    engine = Engine(lab.svc.app)
    try:
        warm(engine, lab, work)
        for n, item in enumerate(lines(ROOT / "inputs/edits.jsonl"), 1):
            tag = item["id"]
            home = OUT / "records" / (tag + ".json")
            first = load(ROOT / "primary/edits/records" / (tag + ".json"))
            was_fast = first["route"]["lane"] == "edit"
            if part == "fast" and not was_fast:
                continue
            if part == "full" and was_fast:
                continue
            rec = run_single(lab, engine, item["text"], first["before"], tag, home)
            if not was_fast or n % 20 == 0:
                print(n, tag, rec["route"]["lane"], rec["commits"], issue(rec), flush=True)
    finally:
        engine.close()
        lab.close()
    records = verify(partial=bool(part))
    print(metrics(records))
    if len(records) == 220:
        save(OUT / "results.json", records)


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else None)
