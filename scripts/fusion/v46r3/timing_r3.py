"""Counterbalanced repeatability on the two frozen engines.

The timed unit is one independent JEV + Stanza request through preview. No Qwen
fallback, persistence, fixture reads or scoring. Charge R3's ordered ledger to
the semantic stage even for robotic utterances. Sessions never share editors.
"""

from collections import Counter
from random import Random
import sys
from time import perf_counter

from bench46 import warm, existing, store
from fastedit_r2 import Revised
from fastedit_r3 import FastEdit
from geometry_r3 import CURRENT, use_ledger
from guard_r3 import LocalLab
from guarded46 import GuardedLab
from judge46 import load
from lock_r3 import checked, dataset, R3
from locked_r2 import R2
from paths46 import ROOT, digest, lines, read, save, freeze, ms
from repeatability import measure, trials
from review46 import stats
from roles_r3 import Ledger

OUT = R3 / "timing"
ARMS = ("old", "new")
COUNTS = dict(
    history=94,
    fresh=160,
    edits=220,
    robot=150,
    spoken=120,
    supplement=40,
    contrast=19,
    old_motion=40,
    old_metric=20,
)
FIELDS = (
    "semantic_ms",
    "jev_ms",
    "stanza_ms",
    "ledger_ms",
    "wall_ms",
    "compile_ms",
    "binding_ms",
    "preview_ms",
)


def cohort():
    yield from trials()
    for s, rows in (
        ("spoken", dataset("spoken")),
        ("contrast", dataset("contrast")),
        ("supplement", lines(R2 / "supplement.jsonl")),
        ("additional", lines(R2 / "holdout.jsonl")),
    ):
        for r in rows:
            kind = s
            if s == "additional":
                if r["group"] in ("move_absolute", "move_relative"):
                    kind = "old_motion"
                elif r["group"] in ("absolute_metric", "relative_metric"):
                    kind = "old_metric"
                else:
                    continue
            yield (
                kind,
                r["id"],
                r["text"],
                read(ROOT / "inputs/scenes" / (r["scene"] + ".json")),
                None,
            )


class TimedEdit(FastEdit):
    """Wire the legacy benchmark's per-call trace to the same input ledger."""

    def parse(self, text, trace, **kwargs):
        current = CURRENT.get()
        if current is not None:
            current.trace = trace
        return super().parse(text, trace, **kwargs)


def probe(engine, tag, text, doc, platform):
    if tag == "old":
        return measure(engine, text, doc, platform)
    start = perf_counter()
    ledger = Ledger(text, engine.names, {})
    cost = ms(start)
    with use_ledger(ledger):
        row = measure(engine, text, doc, platform)
    row["ledger_ms"] = cost
    for field in ("semantic_ms", "wall_ms"):
        row[field] = round(row[field] + cost, 3)
    return row


def plan():
    population = list(cohort())
    counts = Counter(x[0] for x in population)
    assert counts == COUNTS, counts
    assert len(population) == len({k[0:2] for k in population})
    return population


def test():
    lock = checked()
    cases = plan()
    engines = {}
    labs = {}
    try:
        for tag, engine, lab in (
            ("old", Revised, GuardedLab),
            ("new", TimedEdit, LocalLab),
        ):
            current = OUT / "temp" / tag
            labs[tag] = lab(current)
            engines[tag] = engine(labs[tag].svc.app)
            warm(engines[tag], labs[tag], current)
        assert (
            labs["old"].svc.app.pipeline.scene_editor
            is not labs["new"].svc.app.pipeline.scene_editor
        )
        for rep in [1, 2, 3]:
            seq = list(cases)
            Random(46030 + rep).shuffle(seq)
            folder = OUT / str(rep)
            schedule = [[x[0], x[1]] for x in seq]
            path = folder / "order.json"
            if path.is_file():
                assert read(path) == schedule
            else:
                freeze(path, schedule)
            for i, (g, key, text, scene, obs) in enumerate(seq):
                p = folder / f"{g}-{key}.json"
                fpr = digest([lock, rep, i, g, key, text, scene, obs])
                if existing(p, fpr):
                    continue
                data = dict(group=g, id=key, repeat=rep, index=i)
                for tag in ARMS if (i + rep) % 2 else reversed(ARMS):
                    data[tag] = probe(engines[tag], tag, text, scene, obs)
                store(p, fpr, data)
                if i % 100 == 0 or i + 1 == len(seq):
                    print(rep, i + 1, len(seq), flush=True)
    finally:
        for eng in engines.values():
            eng.close()
        for lab in labs.values():
            lab.close()


def metrics(rows):
    return {field: stats(r.get(field) for r in rows) for field in FIELDS}


def summary():
    def signature(p):
        return (p["decision"], p["why"], p["out"])

    checked()
    pooled = {}
    for group, n in COUNTS.items():
        files = sorted((OUT / "1").glob(group + "-*.json"))
        assert len(files) == n, (group, len(files))
        by_id = {
            f.name: [load(OUT / str(r) / f.name) for r in [1, 2, 3]] for f in files
        }
        if group == "robot":
            ids = {x["id"] for x in read(R3 / "audit/robot.json") if x["eligible"]}
            by_id = {a: b for a, b in by_id.items() if b[0]["id"] in ids}
            assert len(by_id) == 146
        items = [v for vs in by_id.values() for v in vs]
        shared = [
            v for v in items if all(v[t]["decision"] in ("edit", "robot") for t in ARMS)
        ]
        data = {"count": len(by_id), "paired_n": len(shared)}
        for t in ARMS:
            drift = [
                key
                for key, vs in by_id.items()
                if len({signature(v[t]) for v in vs}) != 1
            ]
            accepted = [v[t] for v in items if v[t]["decision"] in ("edit", "robot")]
            data[t] = dict(
                accepted=metrics(accepted),
                same=metrics([v[t] for v in shared]),
                gate=metrics([v[t] for v in items]),
                drift=drift,
            )
        data["cross_delta"] = [
            k
            for k, vs in by_id.items()
            if any(signature(v["old"]) != signature(v["new"]) for v in vs)
        ]
        data["common_fast_delta"] = [
            v["id"] for v in shared if signature(v["old"]) != signature(v["new"])
        ]
        pooled[group] = data
        print(
            group,
            [
                (t, data[t]["accepted"]["semantic_ms"], len(data[t]["drift"]))
                for t in ARMS
            ],
            "different",
            len(data["cross_delta"]),
            "shared",
            len(data["common_fast_delta"]),
            flush=True,
        )
    save(R3 / "audit/repeat.json", pooled)


if __name__ == "__main__":
    if "--check" in sys.argv:
        print(checked(), len(plan()))
    else:
        if "--summary" not in sys.argv:
            test()
        summary()
