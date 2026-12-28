"""Additional positive probes, sealed after the last planner change."""

from collections import Counter

from heads45 import key
from shared45 import MODES, digest, freeze, read

from grounding.fast.data import entries, inventory
from grounding.fast.data import load as cases
from grounding.workspace import ROOT


def load(group):
    if group != "fresh":
        return cases(group)
    data = read(ROOT / "inputs/fresh.json")
    if digest(data) != read(ROOT / "inputs/fresh_manifest.json")["fresh"]["sha256"]:
        raise ValueError("changed_cases")
    return data


def make():
    existing = ("original", "new", "checks", "interference", "hard", "blind", "stress")
    old = {row["id"]: row for group in existing for row in cases(group)}
    known = {key(row["text"]) for row in old.values()}
    train = read(ROOT / "classification/balanced/training.json")
    known.update(key(text) for name in ("task", "domain") for text in train[name])
    result = []
    images = {m: {} for m in MODES}
    for serial, (base, relation, arm, text) in enumerate(entries("fresh"), 1):
        assert key(text) not in known, text
        known.add(key(text))
        scenes = {}
        for mode, data in old[base]["modes"].items():
            assert int(arm) <= data["arms"]
            want = dict(data["expected"], arm="arm" + arm, r=relation, m="relation")
            scenes[mode] = dict(data, expected=want)
            obs = inventory(scenes[mode], mode)
            sha = obs["image_sha256"]
            token = digest(obs["objects"])
            assert images[mode].setdefault(sha, token) == token
        result.append(
            {
                "id": f"N{serial:03d}",
                "text": text,
                "lang": "en" if text.isascii() else "zh",
                "category": relation,
                "task": "PickAndPlace",
                "modes": scenes,
            }
        )
    assert len(result) == 16
    meta = {
        "n": len(result),
        "lang": Counter(r["lang"] for r in result),
        "counts": Counter(r["category"] for r in result),
        "observation_hashes": images,
        "sha256": digest(result),
    }
    freeze(ROOT / "inputs/fresh.json", result)
    freeze(ROOT / "inputs/fresh_manifest.json", {"fresh": meta})
    print(meta["lang"], meta["counts"], meta["sha256"])


if __name__ == "__main__":
    make()
