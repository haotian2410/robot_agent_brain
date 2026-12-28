"""Post-hoc only. Are both roles even recoverable from boxes in the global table?"""

from collections import Counter
from pathlib import Path

from PIL import Image
from protocol45 import match_local
from shared45 import quant, save

from grounding.details import context_for, view_for
from grounding.results import ROOT, counts, latency, subset


def details(sample):
    before, after = (subset(st, sample, "real") for st in ("round2", "final"))
    out = []
    for a, b in zip(before, after, strict=True):
        c, ev, path = context_for(b)
        role = ev["expected"]
        row = {"id": c["id"], "source": ev.get("photo", "?")[0], "path": str(path)}
        with Image.open(Path(path)) as im:
            row["size"] = list(im.size)
        for r in (a, b):
            # No class labels, requested names or directions enter this oracle.
            seen = {match_local(o, ev["objects"]) for o in view_for(r)}
            outcome = latency(r)[0]
            possible = all(role[k] in seen for k in ("s", "d"))
            if outcome["correct"]:
                assert possible
            row[r["stage"]] = {
                "seen_s": role["s"] in seen,
                "seen_d": role["d"] in seen,
                "possible": possible,
                "correct": outcome["correct"],
                "accepted": outcome["accepted"],
                "time": outcome["ms"],
                "local": bool((outcome["local"] or {}).get("called")),
            }
        out.append(row)
    return out


def aggregate(rows):
    stats = {
        "photos": len({r["path"] for r in rows}),
        "n": len(rows),
        "resolutions": dict(Counter("x".join(map(str, r["size"])) for r in rows)),
    }
    for name in ["round2", "final"]:
        sample = [r[name] for r in rows]
        stats[name] = {
            **counts(sample),
            "possible": sum(x["possible"] for x in sample),
            "wrong_without_boxes": sum(
                x["accepted"] and not x["possible"] for x in sample
            ),
            "calls": sum(x["local"] for x in sample),
            "wall": quant([x["time"] for x in sample if x["time"] is not None]),
        }
    return stats


if __name__ == "__main__":
    data = details("all_real")
    source = {
        source: aggregate([r for r in data if r["source"] == source])
        for source in ("B", "R", "D", "Z")
    }
    source.update(
        all_real=aggregate(data),
        held=aggregate(details("held")),
        old=aggregate(details("old")),
    )
    for k, v in source.items():
        print(
            k,
            v["photos"],
            *(
                (
                    v[st]["possible"],
                    v[st]["correct"],
                    v[st]["errors"],
                    v[st]["wrong_without_boxes"],
                    v[st]["calls"],
                    v[st]["wall"].get("mean"),
                )
                for st in ("round2", "final")
            ),
        )
    save(ROOT / "audit/coverage.json", {"summary": source, "rows": data})
