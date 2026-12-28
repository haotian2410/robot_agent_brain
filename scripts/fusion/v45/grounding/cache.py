"""Accuracy replay cache. No evaluator labels are sent to Stanza or to JEV."""

import sys
from concurrent.futures import ThreadPoolExecutor

from heads45 import vector
from shared45 import digest, freeze, read
from stanza_slots import Abstain, StanzaSlots, Token, _norm
from transfer.dev import get_tokens
from transfer.train import Branch

from grounding.workspace import ROOT

CACHE = ROOT / "replay" / "features"


def tokens(text):
    p = CACHE / (digest(text) + ".json")
    if not p.exists():
        return get_tokens(text)
    row = read(p)
    if row["text"] != text:
        raise ValueError("cached_text_mismatch")
    if row.get("error"):
        raise Abstain(row["error"])
    return [Token(**x) for x in row["tokens"]]


def readout(text, visual):
    d = read(CACHE / (digest(text) + ".json"))
    if d["text"] != text:
        raise ValueError("cached_text_mismatch")
    return d["vision" if visual else "truth"]


def prep(sets):
    texts = list(
        dict.fromkeys(
            c["text"] for name in sets for c in read(ROOT / "probes" / (name + ".json"))
        )
    )
    engine = StanzaSlots()
    branch = Branch()

    def heads(s):
        return {
            name: branch.decode(vector(branch.client, visual, [s]), s, visual)
            for visual, name in enumerate(("truth", "vision"))
        }

    with ThreadPoolExecutor(1) as pool:
        for j, s in enumerate(texts):
            f = CACHE / (digest(s) + ".json")
            if f.exists():
                assert read(f)["text"] == s
                continue
            task = pool.submit(heads, s)
            engine.trace = {}
            try:
                engine.parse(_norm(s.strip()))
            except Abstain as ex:
                engine.trace["error"] = str(ex)
            freeze(f, dict(text=s, **task.result(), **engine.trace))
            if j % 50 == 0:
                print(j, len(texts), flush=True)
    branch.client.close()
    print("frozen", len(texts))


if __name__ == "__main__":
    prep(sys.argv[1:])
