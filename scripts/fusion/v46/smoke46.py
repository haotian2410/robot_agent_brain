import sys
from paths46 import ROOT, read, lines, save
from service46 import Lab
from runtime46 import Engine, Dual


def main(name, limit):
    w = ROOT / "development" / name
    lab = Lab(w)
    p = Engine(lab.svc.app)
    rows = lines(ROOT / "development/development.jsonl")[:limit]
    for row in rows:
        lab.start(read(ROOT / "inputs/scenes" / (row["scene"] + ".json")))
        hook = Dual(lab, p)
        r = lab.turn(row["text"], hook=hook, retry=True)
        r.update(route=hook.trace)
        save(w / (row["id"] + ".json"), r)
        print(
            row["id"],
            r["text"],
            hook.trace["lane"],
            hook.trace.get("detail", "-"),
            r["model_calls"],
            r["commits"],
            r["result"].get("error"),
            flush=True,
        )
        if len(r["model_calls"]) and limit > 5:
            break
    lab.start(read(ROOT / "inputs/scenes" / ("f-48699cf9b8a1d745f6.json")))
    sc = lab.world.scene
    print(p.scene_table(sc), flush=True)
    for j, t in enumerate(["拿起红色苹果", "把绿色苹果改成黄色", "把左边的苹果放在蓝色苹果的右边"]):
        lab.start(sc.raw_document())
        h = Dual(lab, p)
        r = lab.turn(t, hook=h, retry=True)
        r.update(route=h.trace)
        save(w / f"smoke-{j}.json", r)
        print(
            t,
            h.trace["lane"],
            h.trace.get("detail", "-"),
            r["model_calls"],
            r["commits"],
            r["result"].get("error"),
            flush=True,
        )
    p.close()
    lab.close()


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
