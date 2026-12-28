"""Development-only probes. They never inspect held-out data."""

import sys
import traceback
from collections import Counter
from paths46 import ROOT, read, save, lines
from service46 import Lab
from route46 import Heads
from edit46 import Binder
from slots46 import Names, decode, _norm, Abstain
from grounding.fast.slots import TruthSlots


def inspect(n, label):
    work = ROOT / "development" / label
    lab = Lab(work)
    h = Heads()
    parser = TruthSlots().configure(False)
    names = Names(lab.svc.app.pipeline.asset_catalog)
    binder = Binder(lab.svc.app, names)
    hist = Counter()
    for row in lines(ROOT / "development/development.jsonl")[:n]:
        lab.start(read(ROOT / "inputs/scenes" / (row["scene"] + ".json")))
        op = row["want"]["operation"]
        text = row["text"]
        trace = {}
        error = ""
        gate = h(text)
        ok = gate["operation"] == op
        try:
            parser.trace = {}
            tokens = parser.parse(_norm(text))
            trace.update(parser.trace)
            slots = decode(op, text, tokens, names, trace)
            trace["slots"] = slots.public()
            sc, turn, fence = binder.compile(slots, text, lab.world.scene, trace)
            binder.preview(sc, turn, fence, trace)
            if (
                str(row["want"]["asset"]) != fence.asset.split("/")[-1]
                or row["want"].get("object_id") != fence.target
            ):
                raise RuntimeError("wrong_object")
            if (
                fence.color != row["want"].get("color")
                or slots.region != row["want"].get("region")
                or slots.relation != row["want"].get("relation")
            ):
                raise RuntimeError("wrong_parameter")
        except Exception as exc:
            error = str(exc).splitlines()[0][:105]
            if not isinstance(exc, Abstain):
                trace["error_trace"] = traceback.format_exc()
        trace.update(gate=gate, error=error)
        save(work / (row["id"] + ".json"), trace)
        if not ok or error:
            print(
                row["id"], text, "head=" + (str(gate["operation"]) if not ok else "ok"), error, flush=True
            )
        hist[op, ok, not bool(error)] += 1
    print(hist)
    lab.close()


if __name__ == "__main__":
    inspect(int(sys.argv[1]), sys.argv[2])
