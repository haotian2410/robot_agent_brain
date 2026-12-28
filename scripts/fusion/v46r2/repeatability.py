"""Warm serial timings and stability, separate from the 27B fallback comparison.

A sample never sees the expected answers. The history cohort is selected by the
original eligibility definition and retains the archived pending-state guard.
"""

from collections import Counter
from random import Random
from time import perf_counter
from locked_r2 import checked, ROOT, R2
from paths46 import read, lines, save, ms, digest, B, freeze
from review46 import stats
from attribution import eligible
from judge46 import load, Judge
from protocol45 import observation, mock_clear
from runtime46 import Engine, reason
from fastedit_r2 import Revised
from slots46 import Abstain
from bench46 import warm, store, existing
from robot_agent_brain.web.protocol import validate_web_scene


def trials():
    # Eligibility only selects rows to profile. It cannot force the decision.
    for item in read(R2 / "old/history.json"):
        if not eligible(item):
            continue
        raw = load(ROOT / item["proof"])
        doc = read(raw["before_path"])
        assert digest(doc) == raw["before_sha"]
        if not raw["route"].get("gate"):
            assert raw["route"].get("reason") == "pending_goal_or_unconfirmed_result"
            continue
        yield ("history", item["id"], item["text"], doc, None)
    for group, file in (("fresh", R2 / "holdout.jsonl"), ("edits", ROOT / "inputs/edits.jsonl")):
        for x in lines(file):
            if group == "fresh" and (
                x["want"].get("fast") == False or x["want"].get("domain") != "scene_edit"
            ):
                continue
            yield group, x["id"], x["text"], read(ROOT / "inputs/scenes" / (x["scene"] + ".json")), None
    for x in lines(B / "robot.jsonl"):
        yield "robot", x["id"], x["text"], None, x["modes"]["sim_truth"]


def measure(engine, text, doc, platform):
    scene = validate_web_scene(doc) if doc else None
    obs = observation("sim_truth", platform) if platform else None
    tr = {}
    proposed = None
    decision = "full"
    why = None
    t = perf_counter()
    try:
        gate, tokens = engine.parse(text, tr)
        if gate["lane"] == "edit" and scene is not None:
            turn, _, after = engine.edit(text, gate["operation"], tokens, scene, tr)
            decision = "edit"
            proposed = [turn.scene_edit.model_dump(mode="json", exclude_none=True), after]
        elif gate["lane"] == "robot" and obs is not None:
            preview = engine.robot(
                text,
                gate["operation"],
                tokens,
                obs,
                platform["arms"],
                tr,
                mock_clear(obs, platform["arms"]),
                scene_path=platform["scene_path"],
            )
            assert not preview["dispatchable"] and not preview["executed"]
            proposed = [tr["parameters"], preview["plan"]["skills"]]
            decision = "robot"
        elif gate["lane"] == "full":
            why = gate.get("reason")
        else:
            why = "other_domain"
    except (Abstain, ValueError, LookupError) as err:
        why = reason(err)
    total = ms(t)
    assert tr["gate"]["embedding_calls"] == 1
    return dict(
        decision=decision,
        operation=tr["gate"]["operation"],
        why=why,
        out=digest(proposed),
        wall_ms=total,
        semantic_ms=tr["semantic_ms"],
        jev_ms=tr["gate"]["jev_ms"],
        stanza_ms=tr["stanza_ms"],
        binding_ms=tr.get("binding_ms"),
        preview_ms=tr.get("preview_ms"),
        compile_ms=tr.get("compile_ms"),
    )


def run():
    lock = checked()
    folder = R2 / "performance"
    cases = list(trials())
    counts = Counter(x[0] for x in cases)
    assert counts == dict(history=94, fresh=160, edits=220, robot=150), counts
    print(counts, flush=True)
    judge = Judge()
    engines = {"old": Engine(judge.lab.svc.app), "new": Revised(judge.lab.svc.app)}
    try:
        for k, e in engines.items():
            warm(e, judge.lab, folder / k)
        for run_id in (1, 2, 3):
            order = list(cases)
            Random(46020 + run_id).shuffle(order)
            freeze(folder / str(run_id) / "schedule.json", [[v[0], v[1]] for v in order])
            for i, (g, k, text, doc, platform) in enumerate(order):
                path = folder / str(run_id) / (g + "-" + k + ".json")
                key = digest([lock, run_id, i, k, text, doc, platform])
                if existing(path, key):
                    continue
                data = dict(group=g, id=k, run=run_id, index=i)
                for tag in ("old", "new") if (run_id + i) % 2 else ("new", "old"):
                    data[tag] = measure(engines[tag], text, doc, platform)
                store(path, key, data)
                if (i + 1) % 100 == 0:
                    print(run_id, i + 1, flush=True)
    finally:
        for e in engines.values():
            e.close()
        judge.close()


def summarize():
    out = {}
    for g in ("history", "fresh", "edits", "robot"):
        files = sorted((R2 / "performance/1").glob(g + "-*.json"))
        sample = {
            f.stem: [load(R2 / "performance" / str(rep) / f.name) for rep in [1, 2, 3]] for f in files
        }
        assert len(sample) == dict(history=94, fresh=160, edits=220, robot=150)[g]

        def signature(r):
            return (r["decision"], r["why"], r["out"])

        result = {}
        for t in ["old", "new"]:
            drift = [k for k, r in sample.items() if len({signature(o[t]) for o in r}) > 1]
            items = [x[t] for rows in sample.values() for x in rows]
            kept = [x for x in items if x["decision"] in ("edit", "robot")]
            result[t] = dict(
                n=len(items),
                accepted=len(kept),
                drift=drift,
                decision=dict(Counter(x["decision"] for x in items)),
                semantic=stats(x["semantic_ms"] for x in kept),
                total_fast=stats(x["wall_ms"] for x in kept),
                all=stats(x["wall_ms"] for x in items),
            )
        if g == "robot":
            result["different"] = [
                k
                for k, rows in sample.items()
                if any(signature(o["old"]) != signature(o["new"]) for o in rows)
            ]
        out[g] = result
        print(
            g,
            [
                (t, result[t]["accepted"], result[t]["semantic"]["p95"], len(result[t]["drift"]))
                for t in ("old", "new")
            ],
            flush=True,
        )
    save(R2 / "audit/repeats.json", out)
    return out


if __name__ == "__main__":
    run()
    summarize()
