"""Exercise binding under unseen instance numbers and reversed object order, offline."""

from collections import Counter
from copy import deepcopy
from random import Random

from judge46 import Judge, load
from locked_r2 import R2, ROOT, checked
from paths46 import read, save, digest
from edit46 import objects, props
from stanza_slots import Token
from robot_agent_brain.web.protocol import validate_web_scene
from fastedit_r2 import Revised
from slots46 import Abstain
from runtime46 import reason
from score_pairs import empty_check
from score_pairs import EDIT_GROUPS


def rewritten(doc, platform, generator):
    """Only change independent tabletop objects, never platform IDs or OLS keys."""
    items = objects(doc)
    movable = sorted(items.keys() - platform.keys())
    if not movable:
        return None
    # Do not silently break object references or alter selection evidence.
    assert all(props(items[n], "MetadataRef").get("type") == "model" for n in movable)
    assert not any(
        props(o, cf).get(prop) in movable
        for o in items.values()
        for cf, prop in [("Transform", "parent"), ("Semantic", "support")]
    )
    ids = generator.sample(range(max(items) + 100, max(items) + 1000), len(movable))
    remap = dict(zip(movable, sorted(ids, reverse=True), strict=True))
    new = deepcopy(doc)
    for o in new["objects"]:
        n = o["object_id_in_scene"]
        if n in remap:
            o["object_id_in_scene"] = remap[n]
    new["objects"].reverse()
    return new, remap


def check_rows(judge, engine, rows):
    rng = Random(460231)
    records = []
    platform = objects(judge.template)
    for x in rows:
        if x["group"] not in EDIT_GROUPS or x["new"]["lane"] != "edit":
            continue
        event = load(ROOT / x["new"]["proof"])["turns"][0]
        changed = rewritten(event["before"], platform, rng)
        if changed is None:
            continue
        doc, mapping = changed
        before = digest(doc)
        tr = {"semantic_ms": 0}
        op = event["route"]["gate"]["operation"]
        tokens = [Token(**v) for v in event["route"]["ud"]["tokens"]]
        _, _, after = engine.edit(x["text"], op, tokens, validate_web_scene(doc), tr)
        assert digest(doc) == before
        expect = deepcopy(x["want"])
        for key in ("reference", "object_id"):
            if expect.get(key) in mapping:
                expect[key] = mapping[expect[key]]
        chk = judge.compare(doc, after, expect)
        expected = deepcopy(event["route"]["binding"])
        for k in ("reference", "target"):
            if expected[k] in mapping:
                expected[k] = mapping[expected[k]]
        if tr["binding"] != expected:
            chk["errors"].append("binding_changed")
        records.append(
            dict(
                id=x["id"],
                group=x["group"],
                mapping=mapping,
                source=x["new"]["proof"],
                before=before,
                binding=tr["binding"],
                expected=expected,
                issues=chk["errors"],
                expected_scene=expect,
                observed=chk["info"],
            )
        )
    return records


def given_operation(judge, engine, rows):
    """Counterfactual preflight only, never pass reference IDs/colors to extraction."""
    items = []
    for row in rows:
        x = row["new"]
        if x["fast"]:
            continue
        e = load(ROOT / x["proof"])["turns"][0]
        ud = e["route"].get("ud")
        op = row["want"]["operation"]
        item = dict(
            id=row["id"],
            text=row["text"],
            first=x["why"],
            gate=x["top"],
            gap=x["margin"],
            domain=x["domain"],
            given=op,
            matched=False,
        )
        items.append(item)
        if not ud:
            item["reason"] = "no_ud"
            continue
        tokens = [Token(**v) for v in ud["tokens"]]
        tr = {"semantic_ms": 0}
        try:
            _, _, doc = engine.edit(row["text"], op, tokens, validate_web_scene(e["before"]), tr)
        except (ValueError, LookupError, Abstain) as exc:
            item.update(reason=reason(exc), unresolved=tr.get("unresolved"))
            continue
        # Scoring starts here. This preview does not become an accepted action.
        w = row["want"]
        check = judge.compare(e["before"], doc, w)
        errors = check["errors"]
        if isinstance(w.get("reference"), int) and tr["binding"]["reference"] != w["reference"]:
            errors.append("wrong_anchor")
        if w.get("touching") and abs(check["info"].get("gap_mm", float("inf"))) > 2:
            errors.append("touching")
        if w.get("initial_state") == "empty":
            empty_check(judge, {"after": doc}, check["info"], errors)
        item.update(matched=not errors, errors=errors, facts=check["info"], binding=tr["binding"])
    return items


def main():
    checked()
    judge = Judge()
    engine = Revised(judge.lab.svc.app)
    try:
        tests = check_rows(judge, engine, read(R2 / "audit/fresh.json"))
        for cohort in ("fresh", "edits", "supplement"):
            path = R2 / ("audit/" + cohort + ".json")
            if not path.is_file():
                continue
            rows = read(path)
            if cohort == "fresh":
                rows = [r for r in rows if r["group"] in EDIT_GROUPS]
            counter = given_operation(judge, engine, rows)
            save(R2 / ("audit/oracle-" + cohort + ".json"), counter)
            print(
                cohort,
                len(counter),
                Counter(
                    v.get("reason") or ("matches" if v["matched"] else "incorrect") for v in counter
                ),
            )
    finally:
        engine.close()
        judge.close()
    report = dict(
        n=len(tests),
        groups=dict(Counter(x["group"] for x in tests)),
        diffs=[x["id"] for x in tests if x["issues"]],
        rows=tests,
    )
    save(R2 / "audit/renumber.json", report)
    print({k: v for k, v in report.items() if k != "rows"})


if __name__ == "__main__":
    main()
