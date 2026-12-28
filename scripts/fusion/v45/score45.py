"""Read-only scoring of saved task proposals and RGB jobs. No model or motion clients."""

import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from benchmark45 import audit, getgate, input_context, load, selection
from protocol45 import check_hands, contains
from shared45 import HEADS, MODELS, MODES, R, digest, quant, read, rows, save

PT = R / "visual_placement"
CASES = {c["id"]: c for s in ("eval", "negative") for c in rows(s)}
SPECIAL = {"edge", "region", "shelf", "compartment"}


def raw_point(path):
    try:
        choice = read(path)["response"]["choices"][0]
        return json.loads(choice["message"]["content"])["placements"][0]["point_xy"]
    except (KeyError, IndexError, ValueError):
        return None


def get_points(idx):
    points = {}
    for v in idx.values():
        if "key" not in v or v["key"] in points:
            continue
        k = v["key"]
        p = PT / "jobs" / k
        man = read(p / "manifest.json")
        assert not man["dispatchable"] and not man["executed"]
        obs = read(p / "objects.json")
        c = CASES[man["id"]]
        m = man["mode"]
        ref = c["modes"][m]
        assert (
            digest(Path(ref["image"]).read_bytes())
            == man["image_sha256"]
            == obs["image_sha256"]
        )
        assert man["observation_id"] == obs["observation_id"]
        box = ref.get("region") if c["category"] in SPECIAL else None
        xy = man.get("point", {}).get("point_xy")
        raw = raw_point(p / "call-0.json")
        if man["valid"]:
            place = man["place"]["placement_2d"]
            assert all(
                man[x] == place[x]
                for x in ("observation_id", "image_sha256", "camera_id", "image_size")
            )
            assert (
                (p / "placements.png").exists()
                and (p / "placement_order.json").exists()
                and xy == place["point_xy"]
            )
        points[k] = {
            "key": k,
            "mode": m,
            "id": man["id"],
            "category": c["category"],
            "diagnostic": not man["binding"],
            "bind": man["binding"],
            "valid": man["valid"],
            "point": xy,
            "first": raw,
            "region": box,
            "first_hit": (bool(raw and contains(box, raw)) if box else None),
            "hit": (bool(xy and contains(box, xy)) if box else None),
            "error": man.get("technical") or man.get("rejected"),
            "count": len(man["calls"]),
            "total_ms": sum(x["ms"] for x in man["calls"]),
        }
    return points


def pack(r, idx, jobs):
    route = "/".join(r[x] for x in ("model", "head", "mode", "id"))
    c = CASES[r["id"]]
    spec = c["category"] in SPECIAL
    ok = r["correct"]
    r["special"] = spec
    r["category"] = c["category"]
    r["qualified"] = False
    r["stage"] = "skip"
    if r["head"] == "oracle" or r["split"] == "negative" or not r["accepted"]:
        return
    preview = deepcopy(r["preview"])
    command = preview["commands"][0]
    assert not preview["executed"] and not preview["dispatchable"]
    assert (
        r["obs_id"] == preview["observation_id"] and command["skill_name"] == r["task"]
    )
    if not preview["requires_point"]:
        r["qualified"] = ok and not spec
        r["stage"] = "relation"
    else:
        entry = idx[route]
        place = command["parameters"]["PlaceOn"]
        if "geometry" in entry:
            assert (
                r["mode"] == "sim_truth" and preview["reference_id"] == r["args"]["d"]
            )
            geom = entry["geometry"]
            place.update(target=preview["reference_id"], relation=geom["relation"])
            r.update(stage="geometry", qualified=ok and not spec)
        else:
            tag = entry["key"]
            j = jobs[tag]
            man = read(PT / "jobs" / tag / "manifest.json")
            assert j["id"] == r["id"] and j["mode"] == r["mode"] and not j["diagnostic"]
            assert (
                man["observation_id"] == r["obs_id"]
                and man["image_sha256"] == r["obs_sha"]
            )
            assert (
                command["parameters"]["PickUp"]["target"] == j["bind"]["item"]
                and place["target"] == j["bind"]["target"]
            )
            r.update(stage="point_rejected", point_key=tag, window_hit=j["hit"])
            if not j["valid"]:
                return
            assert (
                man["point"]["item_id"] == j["bind"]["item"]
                and man["point"]["support_id"] == place["target"]
            )
            place.update(man["place"])
            r.update(stage="point", qualified=ok and (not spec or j["hit"] is True))
    path = R / "single_task/previews" / route / "commands.preview.json"
    save(
        path,
        {
            "observation_id": r["obs_id"],
            "image_sha256": r["obs_sha"],
            "mode": r["mode"],
            "case": r["id"],
            "dispatchable": False,
            "executed": False,
            "commands": preview["commands"],
            "point_job": r.get("point_key"),
            "diagnostic_only": True,
        },
    )
    r["file"] = str(path.relative_to(R))


def summarize(rs):
    accepted = [r for r in rs if r["accepted"]]
    wrong = [r for r in accepted if not r["correct"]]
    correct = len(accepted) - len(wrong)
    n = len(rs)
    return {
        "n": n,
        "accepted": len(accepted),
        "correct": correct,
        "wrong": len(wrong),
        "precision": correct / len(accepted) if accepted else None,
        "effective": correct / n if n else None,
        "qualified": sum(x["qualified"] for x in rs)
        if not any(x["head"] == "oracle" for x in rs)
        else None,
        "wrong_slots": dict(Counter(x for r in wrong for x in r.get("diff", []))),
        "rejections": dict(Counter(r["error"] for r in rs if not r["accepted"])),
        "stage": dict(Counter(r["stage"] for r in rs)),
    }


def statistics():
    audit()
    for model in MODELS:
        selection(model)
    idx = read(PT / "index.json")
    jobs = get_points(idx)
    save(PT / "scores.json", jobs)
    rs = []
    gates = []
    for m in MODES:
        for h in HEADS:
            for s in ("eval", "negative"):
                records = [(c, getgate(s, c, m)[h]) for c in rows(s)]
                gates.append(
                    {
                        "mode": m,
                        "head": h,
                        "split": s,
                        "n": len(records),
                        "raw": sum(c["task"] == g["raw_task"] for c, g in records),
                        "threshold": sum(c["task"] == g["task"] for c, g in records),
                        "pass_count": sum(
                            "standard" != g["authorized"] for c, g in records
                        ),
                        "authorized": sum(
                            c["task"] == g["authorized"] for c, g in records
                        ),
                    }
                )
    for m in MODELS:
        for s in ("eval", "negative"):
            for r in load(m, s):
                assert r["executed"] is False and r["dispatchable"] is False
                if r.get("evidence"):
                    assert (R / r["evidence"]).exists()
                pack(r, idx, jobs)
                rs.append(r)
    assert Counter((r["split"], r["head"]) for r in rs) == {
        ("eval", "oracle"): 1350,
        ("eval", "single"): 1350,
        ("eval", "original"): 1350,
        ("negative", "single"): 270,
        ("negative", "original"): 270,
    }
    coverage = []
    for m in MODES:
        for h in (*HEADS, "oracle"):
            for model in MODELS:
                a = [
                    r
                    for r in rs
                    if r["head"] == h and r["mode"] == m and r["model"] == model
                ]
                ev = [r for r in a if r["split"] == "eval"]
                special = [r for r in ev if r["special"]]
                coverage.append(
                    dict(
                        mode=m,
                        head=h,
                        model=model,
                        **summarize(ev),
                        special=summarize(special),
                        eligible_points=sum(
                            r["correct"] and r["stage"] == "point" for r in special
                        ),
                        ordinary=summarize(
                            [
                                r
                                for r in ev
                                if r["category"] not in SPECIAL
                                and CASES[r["id"]]["task"] == "PickAndPlace"
                            ]
                        ),
                        negatives=summarize([r for r in a if r["split"] == "negative"]),
                        language={
                            lang: summarize(
                                [r for r in ev if CASES[r["id"]]["lang"] == lang]
                            )
                            for lang in ("zh", "en")
                        },
                    )
                )
    spatial = []
    for m in MODES:
        alljobs = [v for v in jobs.values() if v["mode"] == m and v["region"]]
        assert len({j["id"] for j in alljobs}) == 20
        for diag in (False, True):
            subset = [j for j in alljobs if j["diagnostic"] == diag]
            spatial.append(
                {
                    "mode": m,
                    "diagnostic": diag,
                    "jobs": len(subset),
                    "cases": len({j["id"] for j in subset}),
                    "raw": sum(j["first_hit"] for j in subset),
                    "valid": sum(j["valid"] for j in subset),
                    "hits": sum(j["hit"] for j in subset),
                }
            )
    frame = {}
    for m in MODES[1:]:
        o = {c["modes"][m]["image"]: input_context(c, m) for c in rows("eval")}
        frame[m] = {
            "n": len(o),
            "time": quant([e["latency_ms"] for e in o.values()]),
            "retries": sum(bool(e.get("first_failure")) for e in o.values()),
        }
    no_hands = 0
    for c in rows("eval"):
        for m in MODES[1:]:
            try:
                check_hands(input_context(c, m), None, c["modes"][m]["arms"])
            except ValueError as ex:
                assert str(ex) == "hands_unverified"
                no_hands += 1
    assert no_hands == 300
    stats = {
        "run": R.name,
        "dispatches": 0,
        "feedback": "simulated_empty",
        "unverified_blocked": no_hands,
        "prompts": {
            m: read(R / f"prompt_comparison/{m}/selected.json") for m in MODELS[1:]
        },
        "gate": gates,
        "coverage": coverage,
        "frames": frame,
        "points": spatial,
        "jobs": {
            "n": len(jobs),
            "valid": sum(j["valid"] for j in jobs.values()),
            "calls": sum(j["count"] for j in jobs.values()),
            "latency_ms": quant([j["total_ms"] for j in jobs.values()]),
        },
        "memory": read(R / "scene_memory/summary.json"),
        "performance": {m: read(R / f"performance/{m}-summary.json") for m in MODELS},
    }
    save(R / "single_task/summary.json", stats)
    save(
        R / "single_task/scores.json",
        [{k: v for k, v in r.items() if k not in ("preview", "tokens")} for r in rs],
    )
    return stats, rs, jobs


if __name__ == "__main__":
    s, rs, jobs = statistics()
    print(s["jobs"], s["points"], s["frames"])
    for c in s["coverage"]:
        print(
            *[
                c[k]
                for k in ("mode", "head", "model", "accepted", "correct", "qualified")
            ],
            c["negatives"]["accepted"],
            c["special"]["correct"],
            c["eligible_points"],
            c["special"]["qualified"],
        )
