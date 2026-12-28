"""Factorial replay of frozen head traces and parsed tokens. Never runs the generator.
Labels and historic successor scenes are used only after each decision.
"""

from collections import Counter
from locked_r2 import checked, R2, ROOT, P
from paths46 import read, save, HISTORY, digest
from judge46 import load, Judge
from review46 import match_reference
from stanza_slots import Abstain, Token
from robot_agent_brain.web.protocol import validate_web_scene
from runtime46 import Engine, reason
from fastedit_r2 import Revised

OK = ("exact", "allocator_only")


def eligible(a):
    return bool(a["reference"] and a["status"] == "scene_updated" and not a["policy_denial"])


def result(engine, data, operation=None):
    tr = data["route"]
    gate = tr.get("gate", {})
    if not tr.get("ud") or (not operation and gate.get("lane") != "edit"):
        return {"exit": tr.get("reason"), "hit": False}
    op = operation or gate["operation"]
    tokens = [Token(**d) for d in tr["ud"]["tokens"]]
    before = read(data["before_path"])
    assert digest(before) == data["before_sha"]
    trace = {"semantic_ms": 0}
    try:
        _, _, doc = engine.edit(data["text"], op, tokens, validate_web_scene(before), trace)
    except (ValueError, LookupError, Abstain) as err:
        return {"exit": reason(err), "hit": False}
    return {"operation": op, "after": doc, "hit": True}


def run():
    checked()
    rows = {t: read(R2 / t / "history.json") for t in ("old", "new")}
    previous = read(P / "audit/history.json")
    earlier = P.with_name(P.name + "-history45") / "analysis.json"
    origin = {x["id"]: x for x in read(earlier)["misses"]} if earlier.exists() else {}
    judge = Judge()
    runners = {"old": Engine(judge.lab.svc.app), "new": Revised(judge.lab.svc.app)}
    matrix = []
    try:
        for a, b, check in zip(*rows.values(), previous, strict=True):
            assert a["id"] == b["id"] == check["id"] and a["text"] == b["text"] == check["text"]
            assert a["alignment"] == check["alignment"] and a["lane"] == check["lane"]
            if not eligible(a):
                assert not eligible(b)
                continue
            trace = {s: load(ROOT / i["proof"]) for s, i in [("old", a), ("new", b)]}
            assert trace["old"]["before_sha"] == trace["new"]["before_sha"]
            assert trace["old"]["route"].get("ud") == trace["new"]["route"].get("ud")
            before = read(trace["new"]["before_path"])
            target = read(HISTORY / b["source"] / "scene.json")
            rec = dict(
                id=b["id"],
                text=b["text"],
                op=b["reference"],
                prev=a["reason"],
                current=b["reason"],
                cohort=origin.get(b["id"], {}).get("underlying"),
                gates={},
            )
            for head, data in trace.items():
                rec["gates"][head] = data["route"].get("gate", {})
                for parser, eng in runners.items():
                    z = result(eng, data)
                    if z["hit"]:
                        z["alignment"] = match_reference(before, z.pop("after"), target)
                        assert z["alignment"] in OK and z["operation"] == b["reference"], (rec, z)
                    rec[head + "_" + parser] = z
                    if head == parser:
                        ref = a if head == "old" else b
                        assert z["hit"] == (ref["alignment"] in OK), (ref, z)
            if not rec["new_new"]["hit"]:
                z = result(runners["new"], trace["new"], b["reference"])
                if z["hit"]:
                    z["alignment"] = match_reference(before, z.pop("after"), target)
                rec["oracle"] = z
            matrix.append(rec)
    finally:
        for eng in runners.values():
            eng.close()
        judge.close()
    assert len(matrix) == 95
    summary = {
        key: sum(r[key]["hit"] for r in matrix) for key in ("old_old", "new_old", "old_new", "new_new")
    }
    changes = Counter(
        "both"
        if x["new_new"]["hit"] and x["old_old"]["hit"]
        else "gain"
        if x["new_new"]["hit"]
        else "loss"
        if x["old_old"]["hit"]
        else "neither"
        for x in matrix
    )
    print(summary, changes)
    print(Counter((x["cohort"], x["new_new"]["hit"]) for x in matrix if x["cohort"]))
    print([(r["id"], r["oracle"]) for r in matrix if "oracle" in r])
    save(R2 / "factorial.json", dict(results=matrix, counts=summary, changes=dict(changes)))


if __name__ == "__main__":
    run()
