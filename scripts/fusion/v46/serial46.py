"""Independent paired timing study. Run alone after the parallel accuracy queue."""

from itertools import permutations
from random import Random
import sys
import time

from atomic46 import AtomicLab
from bench46 import warm, existing, store
from judge46 import Judge, load
from paths46 import ROOT, B, read, lines, freeze, digest, ms, save
from review46 import reads, issue, stats
from route46 import SkipCD
from runtime46 import Engine, Dual
from seal46 import check

OUT = ROOT / "performance/serialized"


def schedule():
    check()
    rng = Random(46)
    full = lines(ROOT / "inputs/edits.jsonl")
    selections = []
    for operation in ("add", "remove", "update_properties"):
        for lang, count in (("zh", 4), ("en", 1)):
            selections.extend(
                rng.sample(
                    [i for i in full if i["lang"] == lang and i["want"]["operation"] == operation], count
                )
            )
    rng.shuffle(selections)
    orders = ["".join(p) for p in permutations("ABC")]
    # Every path takes each start position equally often across 15 triples.
    order = (orders * 2) + ["ABC", "BCA", "CAB"]
    planned = [dict(**i, order=o) for i, o in zip(selections, order, strict=True)]
    freeze(OUT / "schedule.json", planned)
    return planned


def run():
    cases = schedule()
    labs = {
        k: AtomicLab(OUT / k / "scratch", domain=B / "heads/domain.npz" if k == "A" else None)
        for k in "ABC"
    }
    engine = Engine(labs["C"].svc.app)
    try:
        warm(engine, labs["C"], OUT)
        for j, item in enumerate(cases):
            scene = read(ROOT / "inputs/scenes" / (item["scene"] + ".json"))
            for k in item["order"]:
                key = digest([item, scene, k])
                where = OUT / k / "records" / (item["id"] + ".json")
                if existing(where, key):
                    continue
                lab = labs[k]
                lab.start(scene)
                hook = Dual(lab, engine) if k == "C" else SkipCD(engine.heads) if k == "B" else None
                t = time.perf_counter()
                event = lab.turn(item["text"], hook=hook, retry=True)
                event["wall_ms"] = ms(t)
                event.update(id=item["id"], route=hook.trace if hook else {"lane": "full"})
                assert not event["result"].get("executed") and not lab.world.trajectories
                assert event["after"] == read(lab.current)["scene"]
                store(where, key, event)
                print(j + 1, k, item["id"], issue(event), event["ms"], event["wall_ms"], flush=True)
                lab.svc.app.sessions.pop(lab.sid, None)
    finally:
        engine.close()
        for obj in labs.values():
            obj.close()


def measure(partial=False):
    schedule_file = OUT / "schedule.json"
    if partial and not schedule_file.exists():
        return [], {}
    tasks = read(schedule_file)
    index = {r["id"]: r for r in tasks}
    j = Judge()
    try:
        rows = []
        for k in "ABC":
            for i in j.evaluate(k, "performance/serialized/" + k, partial=True):
                event = load(ROOT / i["proof"])
                label = index[i["id"]]
                rows.append(
                    dict(
                        id=i["id"],
                        arm=k,
                        text=i["text"],
                        group=i["group"],
                        order=label["order"],
                        operation=label["want"]["operation"],
                        lane=i["lane"],
                        time_ms=i["ms"],
                        wall_ms=event["wall_ms"],
                        correct=i["correct"],
                        status=issue(event),
                        gen=len(reads(event)),
                        errors=i["errors"],
                        proof=i["proof"],
                    )
                )
            if not partial:
                assert {i["id"] for i in rows if i["arm"] == k} == set(index)
    finally:
        j.close()
    totals = {}
    for k in "ABC":
        s = [r for r in rows if r["arm"] == k]
        totals[k] = dict(
            n=len(s),
            correct=sum(r["correct"] for r in s),
            accepted=sum(r["lane"] == "edit" for r in s),
            gen=sum(r["gen"] for r in s),
            service=stats([r["time_ms"] for r in s]),
            transaction=stats([r["wall_ms"] for r in s]),
        )
    return rows, totals


if __name__ == "__main__":
    if "prepare" in sys.argv:
        print([row["id"] for row in schedule()])
    else:
        run()
        results, aggregate = measure()
        save(OUT / "results.json", results)
        print(aggregate)
