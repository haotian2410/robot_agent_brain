"""Single-client timing separate from the integration runs. Only edit preflight is measured here."""

import random
import time
from paths46 import ROOT, read, lines, ms, freeze, digest, save
from service46 import Lab
from runtime46 import Engine, reason
from robot_agent_brain.web.protocol import validate_web_scene
from slots46 import Abstain
from review46 import stats
from bench46 import store, existing
from seal46 import check


def performance(out=ROOT / "performance"):
    check()
    lab = Lab(out / "scratch")
    start = time.perf_counter()
    engine = Engine(lab.svc.app)
    init = ms(start)
    data = lines(ROOT / "inputs/edits.jsonl")
    dev = lines(ROOT / "development/development.jsonl")
    warm = [
        next(d["text"] for d in dev if d.get("lang", "zh" if not d["text"].isascii() else "en") == u)
        for u in ("zh", "en")
    ]
    rows = []
    for r in warm * 3:
        d = {}
        engine.parse(r, d)
        rows.append(dict(text=r, semantic=d["semantic_ms"], stanza=d["stanza_ms"], jev=d["gate"]["jev_ms"]))
    save(out / f"startup-{time.monotonic_ns()}.json", dict(init_ms=init, warm=rows))
    for i in (1, 2, 3):
        cases = list(data)
        random.Random(46100 + i).shuffle(cases)
        for j, c in enumerate(cases, 1):
            raw = read(ROOT / "inputs/scenes" / (c["scene"] + ".json"))
            scene = validate_web_scene(raw)
            text = c["text"]
            key = digest([i, text, raw])
            dest = out / f"repeat-{i}" / (c["id"] + ".json")
            if existing(dest, key):
                continue
            tr = {}
            why = None
            decision = None
            actual = None
            start = time.perf_counter()
            try:
                g, tokens = engine.parse(text, tr)
                if g["lane"] != "edit":
                    raise Abstain(g.get("reason") or "other_domain")
                turn, fence, after = engine.edit(text, g["operation"], tokens, scene, tr)
                actual = digest(after)
                decision = turn.scene_edit.model_dump(mode="json", exclude_none=True)
            except (ValueError, LookupError, Abstain) as exc:
                why = reason(exc)
            wall = ms(start)
            gate = tr.get("gate", {})
            assert gate.get("embedding_calls") == 1
            store(
                dest,
                key,
                dict(
                    id=c["id"],
                    group=c["group"],
                    lang=c["lang"],
                    text=text,
                    iteration=i,
                    order=j,
                    semantic_ms=round(tr["semantic_ms"], 4),
                    stanza_ms=tr["stanza_ms"],
                    jev_ms=gate["jev_ms"],
                    embedding_ms=gate["embedding_ms"],
                    binding_ms=tr.get("binding_ms"),
                    preview_ms=tr.get("preview_ms"),
                    elapsed_ms=wall,
                    reason=why,
                    decision=decision,
                    proposed_hash=actual,
                ),
            )
        print("pass", i, flush=True)
    from judge46 import load

    results = []
    for case in data:
        rows = [load(out / f"repeat-{i}" / (case["id"] + ".json")) for i in (1, 2, 3)]
        results.extend(rows)
    kept = [r for r in results if r["decision"] is not None]
    drift = [
        c["id"]
        for c in data
        if len(
            {
                digest([row["decision"], row["reason"], row["proposed_hash"]])
                for row in results
                if row["id"] == c["id"]
            }
        )
        != 1
    ]
    agg = dict(
        calls=len(results),
        accepted=len(kept),
        nonidentical=drift,
        feed="isolated client, shared local embedding server",
        all_semantic=stats([r["semantic_ms"] for r in results]),
        accepted_stats={
            k: stats([r[k] for r in kept])
            for k in [
                "semantic_ms",
                "jev_ms",
                "embedding_ms",
                "stanza_ms",
                "binding_ms",
                "preview_ms",
                "elapsed_ms",
            ]
        },
        by_round={
            str(i): stats([r["semantic_ms"] for r in kept if r["iteration"] == i]) for i in (1, 2, 3)
        },
    )
    freeze(out / "summary.json", agg)
    print(agg)
    engine.close()
    lab.close()


if __name__ == "__main__":
    performance()
