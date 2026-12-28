"""User-facing breakdowns computed strictly after inference.

Only human labels and normalized length are used to select cohorts; the
inference stack does not import this file. These cuts can overlap.
"""

from collections import Counter
from statistics import median
import re

from paths46 import read, save
from lock_r3 import R3, checked
from collect_r3 import compare, sets_for_summary
from judge46 import load
from review46 import stats

OUT = R3 / "audit"
SELECTION = ["edits", "fresh", "supplement", "spoken"]


def selected(row):
    expected = row["want"]
    op = expected["operation"]
    if op == "update_properties":
        yield "color_all"
        normalized = row["text"].casefold()
        if re.search("[\u3400-\u9fff]", normalized):
            short = len(re.sub(r"[\W_]+", "", normalized)) <= 10
        else:
            short = len(re.findall(r"\w+", normalized)) <= 6
        if short:
            yield "color_short"
    if op != "add":
        return
    has_anchor = isinstance(expected.get("reference"), int)
    if has_anchor:
        yield "relative_add"
    if expected.get("region"):
        yield "region_add"
    if expected.get("x_cm") is not None:
        yield "point_add"
    constraints = [
        bool(expected.get("color")),
        bool(expected.get("initial_state")),
        bool(expected.get("region")) or has_anchor or expected.get("x_cm") is not None,
        bool(expected.get("touching"))
        or expected.get("center_cm") is not None
        or expected.get("edge_mm") is not None,
    ]
    if sum(constraints) >= 2:
        yield "combined_add"


def focus():
    checked()
    bag = {suite: read(OUT / (suite + ".json")) for suite in SELECTION}
    strata = sets_for_summary(bag)
    info = {}
    for s in SELECTION:
        factors = read(OUT / f"factor-{s}.json")["rows"]
        for f in factors:
            assert f["id"] not in info
            info[f["id"]] = f
    assert len(info) == 600
    output = {}
    for name in ("previous", "spoken", "one_step"):
        items = strata[name]
        cuts = {
            k: [r for r in items if k in set(selected(r))]
            for k in (
                "color_all",
                "color_short",
                "combined_add",
                "relative_add",
                "region_add",
                "point_add",
            )
        }
        cuts["all"] = items

        def metric(rows):
            point = compare(rows)
            point["causes"] = {
                t: Counter(info[r["id"]]["stages"][t] for r in rows if not r[t]["hit"])
                for t in ("old", "new")
            }
            point["components"] = {
                k: sum(info[r["id"]][k]["ok"] for r in rows)
                for k in [
                    "old_old",
                    "new_old",
                    "old_new",
                    "new_new",
                    "old_fixed",
                    "new_fixed",
                ]
            }
            point["pair_ms"] = stats(r["old"]["ms"] - r["new"]["ms"] for r in rows)
            return point

        output[name] = {k: metric(rows) for k, rows in cuts.items() if rows}
    for n, q in output["one_step"].items():
        print(n, q["new"]["n"], q["components"], q["causes"]["new"])
    save(OUT / "specifics.json", output)


def warm():
    all_groups = read(OUT / "repeat.json")
    active = {r["id"] for r in read(OUT / "robot.json") if r["eligible"]}
    rows = []
    for fname in sorted((R3 / "timing/1").glob("*.json")):
        if fname.name == "order.json":
            continue
        data = [load(R3 / f"timing/{n}" / fname.name) for n in (1, 2, 3)]
        first = data[0]
        case = first["id"]
        tag = first["group"]
        if tag == "robot" and case not in active:
            continue
        same = all(
            r[v]["decision"] in ("edit", "robot") for r in data for v in ("old", "new")
        )
        verdict = dict(id=case, group=tag, shared=same)
        for v in ("old", "new"):
            signatures = set((r[v]["decision"], r[v]["out"]) for r in data)
            ok = all(r[v]["decision"] in ("edit", "robot") for r in data)
            verdict[v] = dict(
                drift=len(signatures) != 1,
                accepted=ok,
                **{
                    x: median(r[v][x] for r in data)
                    for x in ("semantic_ms", "wall_ms", "jev_ms", "stanza_ms")
                },
            )
        if tag == "robot":
            verdict["equal"] = all(
                r["old"]["out"] == r["new"]["out"]
                and r["old"]["decision"] == r["new"]["decision"]
                for r in data
            )
        rows.append(verdict)
    assert len(rows) == sum(x["count"] for x in all_groups.values())

    def summarize(items):
        fast = [r for r in items if r["shared"]]
        return dict(
            cases=len(items),
            same_accepted=len(fast),
            both={
                t: {
                    x: stats(r[t][x] for r in fast)
                    for x in ("wall_ms", "semantic_ms", "jev_ms", "stanza_ms")
                }
                for t in ("old", "new")
            },
            changes=[r["id"] for r in items if not r.get("equal", True)],
            drifts={t: sum(r[t]["drift"] for r in items) for t in ("old", "new")},
            paired_wall_delta=stats(
                r["new"]["wall_ms"] - r["old"]["wall_ms"] for r in fast
            ),
            admitted={
                t: dict(
                    n=sum(r[t]["accepted"] for r in items),
                    p=stats(r[t]["semantic_ms"] for r in items if r[t]["accepted"]),
                )
                for t in ("old", "new")
            },
        )

    sets = {
        "robot": summarize([r for r in rows if r["group"] == "robot"]),
        "one_step": summarize(
            [r for r in rows if r["group"] not in ("robot", "history", "contrast")]
        ),
        "history": summarize(
            [r for r in rows if r["group"] in ("history", "contrast")]
        ),
    }
    assert sets["one_step"]["cases"] == 600 and sets["robot"]["cases"] == 146
    print("Median of three, paired coefficient", sets["robot"]["paired_wall_delta"])
    save(OUT / "paired-warm.json", dict(metrics=sets, cases=rows))


if __name__ == "__main__":
    focus()
    if (OUT / "repeat.json").exists():
        warm()
