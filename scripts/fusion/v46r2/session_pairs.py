"""Serial AB/BA comparison with one independent temporary publication store per variant.

No endpoint for a controller exists in this harness. The fixture dictionaries,
IDs and expected answers are never passed to the decision or extraction code.
"""

import sys
from time import perf_counter
from uuid import uuid4
from locked_r2 import checked, R2, ROOT
from paths46 import ms, digest, read, lines, save
from guarded46 import GuardedLab
from runtime46 import Engine, Dual
from fastedit_r2 import Revised
from bench46 import existing, store, warm
from review46 import issue, reads
import prefix46 as prefix


def schedules(suite):
    if suite == "continuation":
        for group in prefix.selected():
            doc = prefix.archived(group[0], "before_scene.json")
            yield doc, [(r["id"], r["text"]) for r in group], False, False
        return
    if suite == "ols":
        for x in read(ROOT / "inputs/strict.json"):
            yield x["before"], [(x["id"], x["text"])], False, False
        return
    if suite == "supplement":
        from spoken_cases import make

        make()  # verify independently sealed inputs
        path = R2 / "supplement.jsonl"
    else:
        path = R2 / "holdout.jsonl" if suite == "fresh" else ROOT / "inputs" / (suite + ".jsonl")
    for x in lines(path):
        doc = read(ROOT / "inputs/scenes" / (x["scene"] + ".json"))
        turns = [(x["id"], text) for text in x.get("steps", [x["text"]])]
        yield doc, turns, x.get("new_task", False), x.get("restart", False)


class Local:
    def __init__(self, tag, cls, work):
        self.lab = GuardedLab(work)
        self.engine = cls(self.lab.svc.app)
        self.tag = tag
        warm(self.engine, self.lab, work)

    def restart(self):
        sid, doc, work = self.lab.sid, self.lab.world.world(), self.lab.work
        self.lab.close()
        self.lab = GuardedLab(work)
        assert self.lab.start(doc, sid=sid) == sid
        self.engine.binder = type(self.engine.binder)(self.lab.svc.app, self.engine.names)

    def close(self):
        self.engine.close()
        self.lab.close()

    def run(self, suite, doc, inputs, new, restart, lock):
        folder = R2 / self.tag / suite
        runid = inputs[0][0]
        path = folder / "records" / (runid + ".json")
        key = digest([lock, self.tag, suite, doc, inputs, new, restart])
        if existing(path, key):
            return "cached"
        lab = self.lab
        sid = lab.start(doc)
        records = []
        for j, (ident, text) in enumerate(inputs):
            if restart and j:
                self.restart()
                lab = self.lab
            hook = Dual(lab, self.engine)
            req = uuid4().hex
            kw = dict(new=bool(new and j), request_id=req)
            begin = perf_counter()
            event = lab.turn(text, hook=hook, retry=True, **kw)
            event.update(id=ident, route=hook.trace, receipt_ms=ms(begin))
            assert event["fresh"] and event["session"] == sid and not event["result"].get("executed")
            assert event["after"] == read(lab.current)["scene"]
            assert not records or records[-1]["after"] == event["before"]
            assert event["commits"] <= 1 and (event["commits"] or event["before"] == event["after"])
            if hook.trace["lane"] in ("edit", "robot"):
                assert not reads(event), (ident, reads(event))
            dup = lab.turn(text, **kw)
            assert dup["idempotent_replay"] and not dup["commits"] and dup["result"] == event["result"]
            event["dup_ok"] = True
            records.append(event)
        store(path, key, dict(public=str(lab.current.relative_to(ROOT)), session=sid, turns=records))
        lab.svc.app.sessions.pop(sid, None)
        for event in records:
            if (event["result"].get("error") or {}).get("code") in (
                "gateway_transport_error",
                "router_unavailable",
                "provider_unavailable",
            ):
                raise RuntimeError("service interrupted; first record preserved " + str(path))
        return [(x["route"]["lane"], issue(x), x["commits"], round(x["ms"])) for x in records]


def main(suites):
    lock = checked()
    arms = [Local(t, cls, R2 / t / "runtime") for t, cls in [("old", Engine), ("new", Revised)]]
    try:
        for suite in suites:
            group_list = list(schedules(suite))
            for i, data in enumerate(group_list):
                result = {}
                for a in arms if i % 2 == 0 else reversed(arms):
                    result[a.tag] = a.run(suite, *data, lock)
                print(suite, i + 1, len(group_list), data[1][0][0], result, flush=True)
            if suite == "continuation":
                for a in arms:
                    prefix.OUT = R2 / a.tag / suite
                    save(prefix.OUT.with_suffix(".json"), prefix.evaluate())
    finally:
        for a in arms:
            a.close()


if __name__ == "__main__":
    main(sys.argv[1:] or ["fresh", "continuation", "edits", "ols", "memory"])
