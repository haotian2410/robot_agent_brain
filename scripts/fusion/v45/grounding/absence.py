"""Independent stress check. Positives and their scores stay frozen."""

from copy import deepcopy

from shared45 import freeze

from grounding.replay import ROOT, data

# These instrument / household classes are absent in the photographed work areas.
# Pair with a visible object, never with a second absent object.
ABSENT = ["钳子", "直尺", "橡皮擦", "西兰花", "棋盘", "铅笔", "电扇", "台灯"]


def probes():
    rows = []
    used = set()
    for sp, mode in (("sim", "sim_vision"), ("real", "real"), ("blind", "real")):
        for c in data(sp):
            ev = deepcopy(c["modes"][mode])
            sha = ev["image_sha256"]
            if sha in used:
                continue
            used.add(sha)
            i = len(rows)
            missing = ABSENT[(i + i // len(ABSENT)) % len(ABSENT)]
            other = next(
                o["label"] for o in ev["objects"] if o["id"] == ev["expected"]["s"]
            )
            assert not any(missing in o["label"] for o in ev["objects"])
            ev["expected"] = None
            a, b = (missing, other) if i % 2 else (other, missing)
            rows.append(
                {
                    "id": f"N{i + 1:03d}",
                    "text": f"把{a}放到{b}右边",
                    "modes": {mode: ev},
                    "lang": "zh",
                    "category": "absent_item",
                    "task": "standard",
                    "absent": missing,
                    "matched": c["id"],
                }
            )
    if len(used) != 52:
        raise ValueError("expected one instruction per new photograph")
    return rows


if __name__ == "__main__":
    freeze(ROOT / "probes/absence.json", probes())
