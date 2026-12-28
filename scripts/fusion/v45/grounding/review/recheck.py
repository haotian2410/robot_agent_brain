"""Replay unchanged observations and parser tokens. Retime only changed requests."""

import sys
from pathlib import Path

from shared45 import digest, freeze, read
from stanza_slots import Token

from grounding.review.bench import OUT, SIDE, VERSION
from grounding.review.slots import ReviewSlots

PRE = OUT.parent / "verified"


def identical(r):
    folder = Path(r["proof"])
    old = read(folder / "analysis.json")
    prior = old["trace"]
    if "tokens" not in prior:
        return False
    frame = read(folder.parent.parent / "world.json")["frame"]
    mode = read(folder.parent.parent / "mode.json")
    assert frame["source"] == r["mode"] and frame["image_sha256"] == r["sha"]
    obj = ReviewSlots.__new__(ReviewSlots)
    obj.configure(True, frame)
    obj.parse = lambda _: [Token(**z) for z in prior["tokens"]]
    args = obj.fill(
        None,
        r["text"],
        frame["objects"],
        mode["arms"],
        on_parsed=lambda: old["jev"]["authorized"],
    )
    return old["parameters"] == args and all(
        prior.get(x) == obj.trace.get(x)
        for x in (
            "operands",
            "missing",
            "source_index",
            "destination_index",
            "modifiers",
            "relations",
            "mentions",
        )
    )


def reuse(publish):
    # No reuse if the binding, VLM, camera or file protocol changes.
    for module in ("runner.py", "points.py", "inventory.py"):
        assert (SIDE / module).read_bytes() == (PRE / "code" / module).read_bytes()
    fingerprint = digest(
        {k.name: digest(k.read_bytes()) for k in (PRE / "code").glob("*.py")}
    )
    assert read(PRE / "version.json")["build"] == fingerprint
    if publish:
        assert len(list((PRE / "direct").glob("*.json"))) == 598
        assert len(list((PRE / "estimate").glob("*.json"))) == 184
        freeze(OUT / "version.json", {"build": VERSION})
    records = {}
    changed = set()
    for name in ("direct", "estimate"):
        for file in sorted((PRE / name).glob("*.json")):
            r = read(file)
            same = identical(r)
            if not same:
                changed.add(file.name)
            records[name + "/" + file.name] = {"unchanged": same, "evidence": str(file)}
    if publish:
        for k, rec in records.items():
            path = Path(rec["evidence"])
            if path.name not in changed:
                freeze(OUT / k, read(path))
        freeze(
            OUT / "reused.json",
            {
                "previous": fingerprint,
                "current": VERSION,
                "recompute": sorted(changed),
                "records": records,
            },
        )
    print("compared", len(records), "recompute", sorted(changed), flush=True)


if __name__ == "__main__":
    reuse("--publish" in sys.argv)
