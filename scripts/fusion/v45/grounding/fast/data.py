"""Frozen, labeled examples for the experiment only. No imports from planner code."""

import os
from collections import Counter
from pathlib import Path

from heads45 import key
from shared45 import MODES, digest, freeze, read, rows
from transfer.features import ROOT as OLD
from transfer.paths import OUT

from grounding.workspace import ROOT

HERE = Path(__file__).parent
HISTORY = Path(os.environ["HISTORY"]).resolve()


def inventory(spec, mode):
    """Only allow a frozen, camera-derived inventory with the exact RGB hash."""
    if mode == "sim_truth":
        from protocol45 import observation

        return dict(observation(mode, spec), path=spec["image"])
    sha = digest(Path(spec["image"]).read_bytes())
    folder = HISTORY / "photos" if spec.get("extra") else OUT / "round2/frames"
    data = read(folder / sha / "observation.json")
    if data["image_sha256"] != sha or data["local"]:
        raise ValueError("foreign_inventory")
    return {
        "objects": data["objects"],
        "camera_id": data["camera_id"],
        "image_sha256": sha,
    }


def entries(name):
    for line in (HERE / (name + ".txt")).read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            yield line.split("|")


def make(holdout=False, extra_stress=False):
    original = rows("eval")
    controls = rows("negative")
    previous = [
        row
        for f in ("sim", "real", "blind", "external")
        for row in read(HISTORY / f"probes/{f}.json")
    ]
    index = {r["id"]: r for r in original + previous}
    known = {key(c["text"]) for c in (original + previous + controls + rows("dev"))}
    old = read(OLD / "samples.json")
    known.update(key(t) for group in ("task", "domain") for t in old[group])
    groups = {
        "original": original[:100],
        "new": [],
        "interference": controls,
        "hard": [],
    }
    specs = (("additions", "new"), ("interference", "hard"))
    if holdout:
        groups = {"checks": [], "blind": []}
        for g in ("new", "hard"):
            known.update(key(r["text"]) for r in load(g))
        specs = (("checks", "checks"), ("blind", "blind"))
    if extra_stress:
        groups = {"stress": []}
        for g in ("new", "hard", "checks", "blind"):
            known.update(key(r["text"]) for r in load(g))
        specs = (("transfer_stress", "stress"),)
    for src, group in specs:
        for j, values in enumerate(entries(src), 1):
            pair, *fields, text = values
            if key(text) in known:
                raise ValueError(f"duplicate instruction {text}")
            known.add(key(text))
            positive = group in ("new", "checks")
            cat = fields[2] if positive else fields[0]
            modes = {}
            for m in MODES:
                real = m == "real"
                origin = pair.split("/")[-1 if real else 0]
                obs = index[origin]["modes"][m]
                want = {}
                if positive:
                    s, d = map(int, fields[int(real)].split())
                    assert s != d and {s, d} <= {o["id"] for o in obs["objects"]}
                    assert int(fields[3]) <= obs["arms"]
                    want = dict(s=s, d=d, r=cat, m="relation", arm="arm" + fields[3])
                modes[m] = dict(obs, expected=want, extra=not origin.startswith("E"))
            groups[group].append(
                dict(
                    id={
                        "new": "A",
                        "hard": "X",
                        "checks": "C",
                        "blind": "B",
                        "stress": "Y",
                    }[group]
                    + f"{j:03d}",
                    text=text,
                    lang="en" if text.isascii() else "zh",
                    task="PickAndPlace" if positive else "standard",
                    category=cat,
                    modes=modes,
                )
            )
    assert list(map(len, groups.values())) == (
        [36] if extra_stress else [24, 48] if holdout else [100, 60, 30, 60]
    )
    metadata = {}
    for group, cases in groups.items():
        by_mode = {}
        for m in MODES:
            sources = {}
            for case in cases:
                spec = case["modes"][m]
                src = inventory(spec, m)
                sha = src["image_sha256"]
                identity = digest(src["objects"])
                assert sources.setdefault(sha, identity) == identity
            by_mode[m] = sources
        meta = dict(
            n=len(cases),
            lang=Counter(c["lang"] for c in cases),
            counts=Counter(c["category"] for c in cases),
            observation_hashes=by_mode,
            sha256=digest(cases),
        )
        metadata[group] = meta
        print(group, meta["n"], meta["lang"], {m: len(h) for m, h in by_mode.items()})
        freeze(ROOT / "inputs" / (group + ".json"), cases)
    freeze(
        ROOT
        / "inputs"
        / (
            "stress_manifest.json"
            if extra_stress
            else "holdout.json"
            if holdout
            else "manifest.json"
        ),
        metadata,
    )


def load(group):
    data = read(ROOT / "inputs" / (group + ".json"))
    manifest = (
        "stress_manifest.json"
        if group == "stress"
        else "holdout.json"
        if group in ("blind", "checks")
        else "manifest.json"
    )
    if digest(data) != read(ROOT / "inputs" / manifest)[group]["sha256"]:
        raise ValueError("changed_cases")
    return data


if __name__ == "__main__":
    make()
    make(holdout=True)
    make(extra_stress=True)
