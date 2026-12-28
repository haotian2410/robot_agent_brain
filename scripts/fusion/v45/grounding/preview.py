"""Check actual VLM placement previews on frozen instructions. No control interface."""

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from footprints45 import choose_near
from shared45 import digest, freeze, read
from spot45 import select

from grounding.registration import register_frame
from grounding.replay import PREVIOUS, ROOT, data, extended, frame_for


def validate_manifest(where, obs, bind, mode, text):
    m = read(where / "manifest.json")
    prev = read(where / "objects.json")
    if (
        m["binding"] != bind
        or m["observation_id"] != obs["observation_id"]
        or m["mode"] != mode
        or m["image_sha256"] != obs["image_sha256"]
        or m["executed"]
        or m["dispatchable"]
        or prev["objects"] != obs["objects"]
        or prev.get("camera_id") != obs.get("camera_id")
    ):
        raise ValueError("point_provenance")
    if m["calls"]:
        import json

        req = read(where / "call-0.json")["request"]["messages"][1]["content"][0][
            "text"
        ]
        if json.loads(req)["instruction"] != text:
            raise ValueError("different_instruction")
    if m["valid"] and (
        m["point"]["item_id"] != bind["item"]
        or m["point"]["support_id"] != bind["target"]
        or m["place"]["target"] != bind["target"]
    ):
        raise ValueError("changed_point_target")
    return m


def jobs(extra=False):
    index, pending = {}, {}
    for split in ("external",) if extra else ("eval", "sim", "real", "blind"):
        cases = {c["id"]: c for c in data(split)}
        for stage in ("round2", "final"):
            for r in read(ROOT / "replay" / stage / (split + ".json")):
                if not r["accepted"] or not r["preview"]["requires_point"]:
                    continue
                k, m, p = r["id"], r["mode"], r["preview"]
                case = cases[k]
                src = case["modes"][m]
                obs = frame_for(case, m, split)
                if stage == "final" and m != "sim_truth":
                    obs = register_frame(obs)
                obs = extended(obs, r.get("additions", []))
                assert (
                    r["obs_id"] == p["observation_id"] == obs["observation_id"]
                    and digest(Path(src["image"]).read_bytes())
                    == obs["image_sha256"]
                    == r["sha"]
                )
                if r.get("inventory_sha"):
                    assert r["inventory_sha"] == digest(obs["objects"])
                label = f"{stage}/{split}/{m}/{k}"
                base = {
                    "executed": False,
                    "dispatchable": False,
                    "observation_id": r["obs_id"],
                    "prior_correct": r["correct"],
                }
                if m == "sim_truth" and p["reference_id"] is not None:
                    evidence = choose_near(
                        src.get("scene_path"), r["args"]["s"], p["reference_id"]
                    )
                    if evidence:
                        index[label] = dict(
                            base, method="geometry", valid=True, geometry=evidence
                        )
                        continue
                v = p["parameters"]
                b = {
                    "item": v["s"],
                    "target": v["d"],
                    "relation": v["r"],
                    "near_reference": p["reference_id"],
                    "layer": v.get("layer"),
                }
                old_sig = digest([r["text"], m, obs["observation_id"], b])[:22]
                sig = digest([old_sig, obs["objects"], obs.get("camera_id"), r["sha"]])[
                    :32
                ]
                old = PREVIOUS / "near" / old_sig
                where = ROOT / "proof/points" / sig
                if (old / "manifest.json").is_file() and read(old / "objects.json")[
                    "objects"
                ] == obs["objects"]:
                    where = old
                pending[sig] = (sig, m, k, r["text"], src["image"], obs, b, where)
                index[label] = dict(
                    base,
                    method="vlm",
                    key=sig,
                    path=str(where),
                    old_record=where == old,
                )
    return index, pending


def run(job):
    sig, m, k, text, path, obs, b, where = job
    if not (where / "manifest.json").is_file():
        if not where.is_relative_to(ROOT):
            raise ValueError("read_only_previous_run")
        select(sig, m, k, text, path, obs, b, where)
    return validate_manifest(where, obs, b, m, text)


if __name__ == "__main__":
    extra = sys.argv[1:] == ["--external"]
    idx, work = jobs(extra)
    print(
        "proposals",
        len(idx),
        "unique points",
        len(work),
        "to run",
        sum(not (j[-1] / "manifest.json").exists() for j in work.values()),
        flush=True,
    )
    with ThreadPoolExecutor(2) as pool:
        responses = dict(zip(work, pool.map(run, work.values())))
    for entry in idx.values():
        if entry["method"] == "vlm":
            res = responses[entry["key"]]
            entry.update(
                valid=res["valid"],
                errors=res.get("rejected", []),
                technical=res.get("technical"),
                point=res.get("point"),
                ms=[t["ms"] for t in res["calls"]],
            )
    freeze(
        ROOT
        / ("comparison/preview-extra.json" if extra else "comparison/preview.json"),
        idx,
    )
    print(
        "passed",
        sum(e["valid"] for e in idx.values()),
        "technical",
        sum(bool(e.get("technical")) for e in idx.values()),
    )
