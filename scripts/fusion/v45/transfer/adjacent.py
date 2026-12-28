"""Follow proposed near placements to the same-frame visual preview or truth geometry."""

from concurrent.futures import ThreadPoolExecutor

from footprints45 import choose_near
from shared45 import digest, freeze, read, rows, save
from spot45 import select

from transfer.paths import OUT
from transfer.replay import CATEGORIES, observation

ADJ = OUT / "near"


def jobs():
    ev = {r["id"]: r for r in rows("eval") if r["category"] in CATEGORIES}
    idx = {}
    view = {}
    for stage in ("check0", "round1", "round2"):
        for r in read(OUT / stage / "eval.json"):
            if (
                r["id"] not in ev
                or not r["accepted"]
                or not r["preview"]["requires_point"]
            ):
                continue
            m, k, p = r["mode"], r["id"], r["preview"]
            case = ev[k]
            src = case["modes"][m]
            obs = observation(case, m, stage == "round2")
            if obs["observation_id"] != p["observation_id"]:
                raise ValueError("stale_proposal")
            label = f"{stage}/{m}/{k}"
            if m == "sim_truth" and p["reference_id"] is not None:
                evidence = choose_near(
                    src["scene_path"], r["args"]["s"], p["reference_id"]
                )
                if evidence:
                    idx[label] = {
                        "method": "geometry",
                        "valid": True,
                        "geometry": evidence,
                    }
                    continue
            v = p["parameters"]
            b = {
                "item": v["s"],
                "target": v["d"],
                "relation": v["r"],
                "near_reference": p["reference_id"],
                "layer": v.get("layer"),
            }
            sig = digest([r["text"], m, obs["observation_id"], b])[:22]
            view[sig] = (sig, m, k, r["text"], src["image"], obs, b, ADJ / sig)
            idx[label] = {"method": "vlm", "key": sig}
    freeze(ADJ / "jobs.json", idx)
    return idx, view


def run(job):
    p = job[-1] / "manifest.json"
    if p.exists():
        d = read(p)
        assert (
            d["binding"] == job[6] and d["observation_id"] == job[5]["observation_id"]
        )
        return d
    return select(*job)


def main():
    idx, view = jobs()
    print("unique", len(view), "all", len(idx), flush=True)
    with ThreadPoolExecutor(2) as pool:
        plans = dict(zip(view, pool.map(run, view.values())))
    for i in idx.values():
        if "key" in i:
            p = plans[i["key"]]
            i.update(
                valid=p["valid"],
                errors=p.get("rejected", []),
                technical=p.get("technical"),
                point=p.get("point"),
                ms=[t["ms"] for t in p["calls"]],
                executed=False,
                dispatchable=False,
            )
    save(ADJ / "index.json", idx)


if __name__ == "__main__":
    main()
