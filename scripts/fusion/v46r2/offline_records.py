"""Project sealed R2 turn records into the original V4.6 read-only test fixture shape."""

from locked_r2 import ROOT, R2, checked
from paths46 import lines, read
from judge46 import load
from bench46 import store, existing


def project():
    checked()
    rows = lines(ROOT / "inputs/edits.jsonl")
    assert len(rows) == 220
    for case in rows:
        source = R2 / "new/edits/records" / (case["id"] + ".json")
        (event,) = load(source)["turns"]
        assert event["text"] == case["text"] and event["dup_ok"]
        key = read(source)["key"]
        dest = ROOT / "primary/edits/records" / source.name
        if not existing(dest, key):
            store(dest, key, event)
        assert load(dest) == event
    print("Projected and verified", len(rows), "single-edit records")


if __name__ == "__main__":
    project()
