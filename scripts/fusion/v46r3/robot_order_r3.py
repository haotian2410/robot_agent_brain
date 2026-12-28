"""Supplementary AB/BA benchmark for the unchanged robot subset.

First/second positions in the mixed three-repeat experiment were balanced
globally, but not within the robot subset. Here every single utterance leads
with each version once. Do not pool these timings with the original series.
"""
from random import Random
from bench46 import warm
from timing_r3 import ARMS, Revised, TimedEdit, LocalLab, GuardedLab, probe
from repeatability import trials
from paths46 import read, save, freeze
from lock_r3 import checked, R3
from judge46 import load
from review46 import stats

OUT = R3 / "audit"
WORK = R3 / "robot-order"


def signature(r):
    return r["decision"], r["out"], r["why"], r["operation"]


def profile():
    lock = checked()
    active = {r["id"] for r in read(OUT / "robot.json") if r["eligible"]}
    items = [v for v in trials() if v[0] == "robot" and v[1] in active]
    assert len(items) == 146
    engines, labs, pairs = {}, {}, []
    try:
        for tag, lab, engine in (
            ("old", GuardedLab, Revised), ("new", LocalLab, TimedEdit)
        ):
            labs[tag] = lab(WORK / tag)
            engines[tag] = engine(labs[tag].svc.app)
            warm(engines[tag], labs[tag], WORK / tag)
        Random(463).shuffle(items)
        for rep in (0, 1):
            for index, (_, uid, text, scene, obs) in enumerate(items):
                order = list(ARMS if (index + rep) % 2 else reversed(ARMS))
                path = WORK / f"{rep}-{uid}.json"
                if not path.exists():
                    sample = {tag: probe(engines[tag], tag, text, scene, obs)
                              for tag in order}
                    freeze(path, dict(rep=rep, id=uid, lock=lock, text=text,
                                      order=order, times=sample))
                data = read(path)
                assert data["order"] == order and data["lock"] == lock
                assert data["text"] == text
                pairs.append(data)
                if (index + 1) % 50 == 0:
                    print(rep, index + 1, flush=True)
    finally:
        for engine in engines.values():
            engine.close()
        for lab in labs.values():
            lab.close()
    changes = set()
    shared = []
    for uid in sorted(active):
        a, b = [p for p in pairs if p["id"] == uid]
        assert a["order"] == list(reversed(b["order"]))
        original = load(R3 / "timing" / "1" / f"robot-{uid}.json")
        runs = [p["times"][t] for p in (a, b) for t in ARMS]
        if any(signature(s) != signature(original["old"]) for s in runs):
            changes.add(uid)
        if all(s["decision"] == "robot" for s in runs):
            shared.extend((a, b))
    records = {}
    for tag in ARMS:
        records[tag] = {}
        for pos, key in [(0, "first"), (1, "second"), (None, "combined")]:
            rows = [r["times"][tag] for r in shared
                    if pos is None or r["order"][pos] == tag]
            records[tag][key] = {
                field: stats(x[field] for x in rows)
                for field in ("wall_ms", "semantic_ms", "jev_ms", "stanza_ms")
            }
    summary = dict(lock=lock, eligible=len(active), shared=len(shared) // 2,
                   changes=sorted(changes), calls=len(pairs) * 2, result=records)
    print(summary, flush=True)
    save(OUT / "robot-order.json", summary)


if __name__ == "__main__":
    profile()

