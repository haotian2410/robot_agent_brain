"""Preserve terminal transport failures and retry only evidenced capacity failures, in a new session."""

from __future__ import annotations
from paths46 import ROOT, lines, digest, freeze
from bench46 import existing, store
from seal46 import check
from service46 import Lab
from runtime46 import Dual, Engine
from route46 import SkipCD
from judge46 import load

OUT = ROOT / "technical"


def register():
    incidents = [
        ("controls/B", "E051", "edits"),
        ("primary/boundaries", "X004", "boundaries"),
    ]
    info = []
    for group, key, src in incidents:
        original = ROOT / group / "records" / (key + ".json")
        data = load(original)
        assert (
            data["result"]["error"]["code"] == "provider_error"
            and data["before"] == data["after"]
            and data["commits"] == 0
        )
        assert (
            data["text"]
            == next(x for x in lines(ROOT / "inputs" / (src + ".jsonl")) if x["id"] == key)["text"]
        )
        info.append(
            dict(
                group=group,
                key=key,
                text=data["text"],
                initial=str(original.relative_to(ROOT)),
                sha256=digest(original.read_bytes()),
                cause="concurrent_context_capacity",
                service="technical/overflow/service.log",
            )
        )
    freeze(OUT / "incidents.json", info)
    return info


def retry():
    check()
    for item in register():
        k = item["key"]
        root = OUT / "retry" / item["group"]
        request = digest(item)
        record = root / "records" / (k + ".json")
        if existing(record, request):
            continue
        lab = Lab(root / "scratch")
        engine = Engine(lab.svc.app)
        try:
            initial = load(ROOT / item["initial"])
            lab.start(initial["before"])
            h = SkipCD(engine.heads) if item["group"] == "controls/B" else Dual(lab, engine)
            r = lab.turn(item["text"], hook=h, retry=True)
            r.update(route=h.trace, id=k, initial_attempt=item["initial"])
            store(record, request, r)
            print(k, r["result"].get("outcome"), r["commits"], r["model_calls"], flush=True)
        finally:
            engine.close()
            lab.close()


if __name__ == "__main__":
    retry()
