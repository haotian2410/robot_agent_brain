"""Read-only evidence audit. Verify every matched pair, image ID and preview file."""

from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

from shared45 import digest, read, save

from grounding.results import BRANCHES, ROOT, cases, counts, key, pair, records, subset


def isolated(x):
    assert x["executed"] is False and x["dispatchable"] is False


@cache
def sha(path):
    return digest(Path(path).read_bytes())


def check_turn(r, totals):
    isolated(r)
    if r["ms"] is None:
        assert not r["accepted"] and r["reason"] == "no_observation"
        totals["missing_observation"] += 1
        return
    totals["turns"] += 1
    path = Path(r["proof"]).resolve()
    assert path.is_relative_to((ROOT / "runtime/field" / r["stage"]).resolve())
    entry = read(path / "result.json")
    isolated(entry)
    assert path.name == digest(entry["request_id"])
    assert entry["mode"] == r["mode"]
    assert (entry["status"] == "preview") == r["accepted"]
    ready = path / "commands.preview.json"
    assert ready.is_file() == r["accepted"]
    if r["mode"] != "sim_truth":
        w = read(path.parents[1] / "world.json")
        assert set(w["confirmed_hands"].values()) == {"empty"}
        assert len(w["predictions"]) == int(r["accepted"])
        assert w["frame"]["observation_id"] == entry["observation_id"]
        assert set(w["receipts"]) == {"initial"}
        totals["camera_states"] += 1
    if not r["accepted"]:
        return
    pkt = read(ready)
    isolated(pkt)
    plan = entry["preview"]
    isolated(plan)
    assert pkt["observation_id"] == plan["observation_id"] == entry["observation_id"]
    assert pkt["commands"] == plan["commands"] and len(pkt["commands"]) == 1
    task = pkt["commands"][0]
    step = plan["plan"]["skills"][0]
    assert task["skill_name"] == step["skill"] == "PickAndPlace"
    assert task["arm"] == step["arm"] == r["args"]["arm"]
    pick = task["parameters"]["PickUp"]["target"]
    place = task["parameters"]["PlaceOn"]
    assert pick == r["args"]["s"] and pick != place["target"]
    sp = "eval" if r["split"] in ("regions", "scope") else r["split"]
    img = cases(sp)[r["id"]]["modes"][r["mode"]]["image"]
    assert pkt["image_sha256"] == sha(img)
    if r["mode"] != "sim_truth":
        tab = {x["id"]: x["entity_id"] for x in w["frame"]["objects"]}
        assert tab[pick] == pkt["entities"]["s"]
        assert tab[r["args"]["d"]] == pkt["entities"]["d"]
        assert place["target"] in tab
        assert w["frame"]["image_sha256"] == pkt["image_sha256"]
    if "placement_2d" in place:
        src = place["placement_2d"]
        for field in ("observation_id", "image_sha256"):
            assert src[field] == pkt[field]
        assert all(0 <= x <= 1000 for x in src["point_xy"])
        assert (
            read(path / "point/manifest.json")["point"]["point_xy"] == src["point_xy"]
        )
        totals["placement_2d"] += 1
    totals["preview_files"] += 1


def main():
    stats = Counter()
    pairs = defaultdict(dict)
    rows = read(ROOT / "comparison/field.json") + read(
        ROOT / "comparison/field-extra.json"
    )
    assert len(rows) == 1152
    for kind in ("regions", "scope"):
        result = ROOT / "audit" / kind / "independent.json"
        if result.exists():
            extra = read(result)
            assert len(extra) == 120
            rows += extra
    for r in rows:
        assert r["stage"] not in pairs[key(r)]
        pairs[key(r)][r["stage"]] = r
        check_turn(r, stats)
    for p in pairs.values():
        assert set(p) == set(BRANCHES)
        for k in ["text", "mode", "id", "split"]:
            assert p["round2"][k] == p["final"][k]
    stats["paired_inputs"] = len(pairs)
    stats["rows"] = len(rows)
    assert not list(ROOT.rglob("commands.json"))
    stats["dispatch_files"] = 0
    report = read(ROOT / "report.json")
    for name, g in report["comparisons"].items():
        if "preview_pair" not in g:
            continue
        groups = []
        for stage in BRANCHES:
            items = [pairs[key(r)][stage] for r in subset(stage, *name.split("/"))]
            score = counts(items)
            assert all(g[stage]["timing"]["preview"][k] == v for k, v in score.items())
            groups.append(items)
        assert pair(*groups) == g["preview_pair"]
    for sp in (
        "eval",
        "sim",
        "real",
        "blind",
        "external",
        "negative",
        "holdout",
        "absence",
        "challenge",
    ):
        a, b = (records(s, sp) for s in BRANCHES)
        assert len(a) == len(b)
        for u, v in zip(a, b, strict=True):
            assert key(u) == key(v) and u["text"] == v["text"]
            assert u.get("obs_id") == v.get("obs_id") and u.get("sha") == v.get("sha")
            for x in (u, v):
                isolated(x)
                if x["mode"] == "sim_truth":
                    assert not x.get("trace", {}).get("local")
                if "preview" in x:
                    isolated(x["preview"])
        stats["scored_pairs"] += len(a)
    seen = set()
    for sp in ("real", "blind", "external"):
        imgs = {sha(c["modes"]["real"]["image"]) for c in cases(sp).values()}
        assert len(imgs) * 2 == len(cases(sp)) and not seen.intersection(imgs)
        seen.update(imgs)
    assert len(seen) == 64
    stats["distinct_new_photos"] = len(seen)
    save(ROOT / "regression/verified.json", dict(stats))
    print("PASS", dict(stats))


if __name__ == "__main__":
    main()
