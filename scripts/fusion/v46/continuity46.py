"""Live-model memory comparison in new isolated sessions, including idempotent retries."""

from __future__ import annotations
from paths46 import B, ROOT, lines, read, save, digest, freeze
from bench46 import existing, store
from seal46 import check
from service46 import Lab
from runtime46 import Dual, Engine
from candidate46 import ShortEngine
from review46 import memory


def repeat(variant, folder, keys=None, *, force_new=False, commands=None, lab_type=Lab):
    check()
    assert variant in ("A", "C", "short")
    work = ROOT / folder
    labels = commands if commands is not None else lines(ROOT / "inputs/memory.jsonl")
    engine = None

    def open_lab():
        return lab_type(work / "scratch", domain=B / "heads/domain.npz" if variant == "A" else None)

    lab = open_lab()
    if variant != "A":
        engine = (ShortEngine if variant == "short" else Engine)(lab.svc.app)
    try:
        for row in labels:
            if keys and row["id"] not in keys:
                continue
            scene = read(ROOT / "inputs/scenes" / (row["scene"] + ".json"))
            new = force_new or row["new_task"]
            key = digest([variant, row["steps"], scene, new, row["restart"]])
            path = work / "records" / (row["id"] + ".json")
            if existing(path, key):
                continue
            lab.start(scene)
            turns = []
            for i, text in enumerate(row["steps"]):
                if i and row["restart"]:
                    sid = lab.sid
                    snapshot = lab.world.world()
                    lab.close()
                    lab = open_lab()
                    lab.start(snapshot, sid=sid)
                    assert lab.sid == sid
                    if engine:
                        engine.binder = type(engine.binder)(lab.svc.app, engine.names)
                hook = Dual(lab, engine) if engine else None
                r = lab.turn(text, hook=hook, new=(new and i > 0), retry=True)
                r.update(route=hook.trace if hook else {"lane": "full"})
                turns.append(r)
                save(work / "checkpoints" / f"{row['id']}-{r['task_id']}.json", r)
            store(path, key, dict(id=row["id"], turns=turns))
            print(
                row["id"],
                folder,
                [(r["route"]["lane"], r["commits"], r["result"].get("outcome")) for r in turns],
                flush=True,
            )
            lab.svc.app.sessions.pop(lab.sid, None)
    finally:
        if engine:
            engine.close()
        lab.close()


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["baseline", "diagnose"])
    opt = ap.parse_args()
    if opt.mode == "baseline":
        repeat("A", "controls/continuity")
        rows = memory("controls/continuity")
        save(ROOT / "audit/memoryA.json", rows)
        print("A", sum(x["correct"] for x in rows), len(rows))
    else:
        failures = [x["id"] for x in memory() if not x["correct"]]
        freeze(ROOT / "diagnostic/memory/list.json", failures)
        if failures:
            for j in range(2):
                repeat("C", f"diagnostic/memory/repeat-{j + 1}", failures)
            # A separate API control tests the explicit independent-task branch only.
            candidates = [x["id"] for x in memory() if x["group"] == "missing" and x["id"] in failures]
            if candidates:
                repeat("C", "diagnostic/memory/explicit", candidates, force_new=True)
