"""Change every tabletop object ID and object order, holding the utterance constant.

This is a separate post-freeze binding test. A changed ID must follow its physical
object. It uses cached linguistic evidence but always reruns catalog and geometry.
It is not an additional independent utterance and is not added to coverage.
"""

from collections import Counter
from copy import deepcopy
from random import Random
import sys

from judge46 import Judge, load, objmap, value
from lock_r3 import R3, checked
from paths46 import ROOT, digest, save
from fastedit_r3 import FastEdit
from identify_r3 import correct_preview, rows
from robot_agent_brain.web.protocol import validate_web_scene
from runtime46 import reason
from stanza_slots import Abstain, Token


def permute(doc, uid):
    rng = Random("R3 instance independence " + uid)
    out = deepcopy(doc)
    ids = objmap(out)
    move = [
        n
        for n, o in ids.items()
        if value(o, "MetadataRef").get("type") == "model"
        and value(o, "Semantic").get("support")
        and value(o, "Transform").get("parent") is None
    ]
    if not move:
        return {}, out
    mapping = dict(
        zip(move, rng.sample(range(max(ids) + 5, max(ids) + 300), len(move)))
    )
    for n, o in ids.items():
        o["object_id_in_scene"] = mapping.get(n, n)
        for kind, key in (("Transform", "parent"), ("Semantic", "support")):
            p = value(o, kind)
            if p.get(key) in mapping:
                p[key] = mapping[p[key]]
    out["objects"].reverse()
    return mapping, out


def probe(judge, engine, suite, x):
    r = x["new"]
    if not r["hit"] or r["lane"] != "edit":
        return None
    bind = r.get("binding") or {}
    if bind.get("target") is None and bind.get("reference") is None:
        return None
    e = load(ROOT / r["proof"])["turns"][0]
    mapping, doc = permute(e["before"], suite + x["id"])
    need = [n for n in (bind.get("target"), bind.get("reference")) if n is not None]
    assert need and all(n in mapping for n in need), (suite, x["id"], need, mapping)
    log = {"semantic_ms": 0}
    snap = digest(doc)
    want = dict(x["want"])
    for col in ("object_id", "reference"):
        if want.get(col) in mapping:
            want[col] = mapping[want.get(col)]
    alt = dict(x, want=want)
    result = dict(
        id=x["id"],
        suite=suite,
        text=x["text"],
        mapping=mapping,
        original=bind,
        kind=want["operation"],
        expected=want,
        before_sha=snap,
        proof=r["proof"],
        passed=False,
    )
    try:
        tokens = [Token(**d) for d in e["route"]["ud"]["tokens"]]
        _, _, preview = engine.edit(
            x["text"], e["route"]["operation"], tokens, validate_web_scene(doc), log
        )
    except (ValueError, LookupError, Abstain) as ex:
        result["blocked"] = reason(ex)
    else:
        ok = correct_preview(judge, alt, doc, preview, log)
        expected = {
            k: mapping.get(bind.get(k), bind.get(k)) for k in ("target", "reference")
        }
        assert doc != preview
        result.update(
            chosen=log.get("binding"),
            after_sha=digest(preview),
            passed=bool(
                ok and all(log["binding"].get(k) == v for k, v in expected.items())
            ),
        )
    assert snap == digest(doc)
    return result


def run(groups):
    checked()
    judge = Judge()
    engine = FastEdit(judge.lab.svc.app)
    try:
        for suite in groups:
            group = [
                v
                for x in rows(suite)
                if (v := probe(judge, engine, suite, x)) is not None
            ]
            summary = dict(
                n=len(group),
                passed=sum(item["passed"] for item in group),
                operations=Counter(item["kind"] for item in group),
                missed=[item["id"] for item in group if not item["passed"]],
            )
            print(suite, summary, flush=True)
            save(
                R3 / f"audit/permuted-{suite}.json",
                dict(summary=summary, records=group),
            )
    finally:
        engine.close()
        judge.close()


if __name__ == "__main__":
    run(sys.argv[1:] or ["edits", "supplement", "fresh", "spoken", "contrast"])
