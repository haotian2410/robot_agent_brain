"""Paired, pre-execution ablation of the edit head. The default lab stays on its frozen classifier."""

from collections import Counter
from paths46 import ROOT, lines, read, save, digest
from runtime46 import Engine
from service46 import Lab
from short46 import ALT
from independent46 import variant_readout, lock
from bench46 import existing, store, warm
from robot_agent_brain.web.protocol import validate_web_scene
from judge46 import Judge, load
import history46
from review46 import history
from seal46 import check


class ShortEngine(Engine):
    def __init__(self, app):
        super().__init__(app)
        self.heads.edit = variant_readout()


def ablation():
    from slots46 import Abstain
    from runtime46 import reason
    from ols46 import UNSUPPORTED

    check()
    lock()
    w = ALT / "shadow"
    lab = Lab(w / "scratch")
    engine = ShortEngine(lab.svc.app)
    warm(engine, lab, w)
    judge = Judge()
    for group in ("edits", "boundaries", "negative"):
        for row in lines(ROOT / "inputs" / (group + ".jsonl")):
            key = row["id"]
            path = w / group / "records" / (key + ".json")
            doc = read(ROOT / "inputs/scenes" / (row["scene"] + ".json"))
            sc = validate_web_scene(doc)
            request = digest([row["text"], doc, engine.heads.edit.sha])
            if existing(path, request):
                continue
            tr = {"lane": "full"}
            candidate = doc
            try:
                gate, tokens = engine.parse(row["text"], tr)
                if gate["lane"] == "edit":
                    _, _, candidate = engine.edit(row["text"], gate["operation"], tokens, sc, tr)
                    tr.update(lane="edit", operation=gate["operation"])
                else:
                    raise Abstain(gate.get("reason") or "not_edit_lane")
            except (ValueError, LookupError, Abstain) as exc:
                tr.update(reason=reason(exc), detail=str(exc)[:240])
                if reason(exc) == UNSUPPORTED:
                    tr["lane"] = "diagnostic"
            store(
                path,
                request,
                dict(
                    id=key,
                    text=row["text"],
                    before=doc,
                    after=candidate,
                    route=tr,
                    commits=0,
                    model_calls=[],
                    ms=tr.get("semantic_ms"),
                    private_preview=True,
                ),
            )
        print(
            group,
            Counter(load(p)["route"]["lane"] for p in (w / group / "records").glob("*.json")),
            flush=True,
        )
    results = judge.evaluate("C", str((w / "edits").relative_to(ROOT)))
    save(ALT / "shadow.json", results)
    print("typed edit module", Counter((r["fast"], r["correct"]) for r in results), flush=True)
    judge.close()
    engine.close()
    lab.close()


def replay():
    check()
    lock()
    history46.run(ALT / "history", engine_type=ShortEngine)
    results = history("calibration/history")
    save(ALT / "history.json", results)
    print("history", Counter(x["alignment"] for x in results), flush=True)


if __name__ == "__main__":
    replay()
    ablation()
