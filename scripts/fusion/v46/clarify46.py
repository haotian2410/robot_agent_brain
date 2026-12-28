"""Independent follow-up on catalog questions and explicit second-turn choices."""

import sys
from paths46 import ROOT, read, lines, freeze, digest, save
from judge46 import Judge, load
from guarded46 import GuardedLab
from bench46 import store, existing
from runtime46 import Dual, Engine
from seal46 import check
from review46 import issue

OUT = ROOT / "publication" / "responses"


def inputs():
    # Hold the first command and scene constant. Exercise the two distinct
    # alternatives after explicit user clarification, never pass labels to U.
    rows = [r for r in lines(ROOT / "inputs/edits.jsonl") if r["id"] in ("E036", "E067")]
    cases = []
    for sample in rows:
        trial = load(ROOT / "publication/guarded/records" / (sample["id"] + ".json"))
        variants = trial["route"]["unresolved_variants"]
        for choice in variants:
            key = choice["ref"].split("/")[-1]
            cases.append(
                dict(
                    id=sample["id"] + "-" + key,
                    scene=sample["scene"],
                    first=sample["text"],
                    options=[s["name"] for s in variants],
                    second=f"我选 {choice['name']} 这一款。",
                    want=dict(sample["want"], asset=int(key)),
                )
            )
    freeze(OUT / "cases.json", cases)
    return cases


def additional(cases):
    """Unseen replies, distinct from the two authorized choices per site."""
    pair = [c for c in cases if c["scene"] != "empty"]
    left, right = pair
    menu = [c["want"]["asset"] for c in pair]
    fresh = next(r for r in lines(ROOT / "inputs/edits.jsonl") if r["id"] == "E001")
    rows = [
        ("取消", "取消刚才的新增。", {}, False),
        ("新任务", fresh["text"], fresh["want"], True),
        ("未选择", "我还没决定，暂时别加。", {}, False),
        ("编号", f"我选 #{menu[0]} 这一款。", left["want"], False),
        ("未提供", "我选 #99999 这一款。", {}, False),
        ("两款待定", f"{left['options'][0]} 和 {left['options'][1]} 哪个好？", {}, False),
        ("否定", f"别选 {right['options'][1]}。", {}, False),
        ("编号", f"选 #{menu[1]}。", right["want"], False),
    ]
    output = [
        {**left, "id": f"D{n:03}", "check": name, "second": second, "want": want, "fresh": new}
        for n, (name, second, want, new) in enumerate(rows, 1)
    ]
    for no, asset in enumerate((39, 155), 1):
        output.append(
            dict(
                id=f"P{no:03}",
                first="Add a plate.",
                second=f"I choose #{asset}.",
                scene="table",
                check="英文选款",
                want=dict(fresh["want"], asset=asset),
                options=["#39", "#155"],
                fresh=False,
            )
        )
    freeze(OUT / "additional.json", output)
    return output


def test():
    check()
    lab = GuardedLab(OUT / "scratch")
    engine = Engine(lab.svc.app)
    judge = Judge()
    cases = inputs()
    if OUT.name.startswith("dialogue"):
        cases = additional(cases)
    items = []
    try:
        for c in cases:
            sc = read(ROOT / "inputs/scenes" / (c["scene"] + ".json"))
            path = OUT / "records" / (c["id"] + ".json")
            key = digest([sc, c])
            if not existing(path, key):
                sid = lab.start(sc)
                turns = []
                for name in ("first", "second"):
                    if name == "second" and c["id"].endswith("-34"):
                        lab.close()
                        lab = GuardedLab(OUT / "scratch")
                        lab.start(turns[0]["after"], sid=sid)
                        engine.binder = type(engine.binder)(lab.svc.app, engine.names)
                    route = Dual(lab, engine)
                    new = name == "second" and c.get("fresh", False)
                    outcome = lab.turn(c[name], hook=route, retry=True, new=new)
                    replay = lab.turn(
                        c[name], hook=Dual(lab, engine), retry=True, request_id=outcome["request"], new=new
                    )
                    assert (
                        replay["idempotent_replay"]
                        and replay["commits"] == 0
                        and replay["result"] == outcome["result"]
                    )
                    outcome["route"] = route.trace
                    assert not outcome["result"].get("executed")
                    turns.append(outcome)
                assert (
                    turns[0]["commits"] == 0
                    and turns[0]["before"] == turns[0]["after"] == turns[1]["before"]
                )
                assert read(lab.current)["scene"] == turns[1]["after"]
                store(path, key, dict(turns=turns))
                lab.svc.app.sessions.pop(sid, None)
            first, second = load(path)["turns"]
            reply = first["result"].get("reply") or ""
            question_ok = (
                first["result"]["outcome"] == "clarification_required"
                and all(s in reply for s in c["options"])
                and ("？" in reply or "?" in reply)
            )
            if c["want"]:
                score = judge.compare(second["before"], second["after"], c["want"], second)
            else:
                intent = (
                    second["result"]
                    .get("metrics", {})
                    .get("context_decomposition", {})
                    .get("decision", {})
                    .get("intent")
                    or ""
                )
                problems = []
                if second["before"] != second["after"] or second["commits"]:
                    problems.append("unexpected_change")
                if (
                    c["check"] == "取消"
                    and "cancel" not in intent
                    and second["result"]["outcome"] not in {"cancelled", "canceled"}
                ):
                    problems.append("cancel_not_confirmed")
                score = dict(correct=not problems, errors=problems, info={"intent": intent})
            result = dict(
                **c,
                question=reply,
                clarified=question_ok,
                first_status=issue(first),
                receipt=second["commits"],
                second_status=issue(second),
                second_reply=second["result"].get("reply"),
                correct=score["correct"],
                errors=score["errors"],
                info=score["info"],
                proof=str(path.relative_to(ROOT)),
            )
            items.append(result)
            print(c["id"], reply, result["second_status"], result["correct"], result["errors"], flush=True)
    finally:
        lab.close()
        engine.close()
        judge.close()
    save(OUT / "results.json", items)


if __name__ == "__main__":
    if sys.argv[1:]:
        if (
            len(sys.argv) != 2
            or not sys.argv[1].startswith(("trial", "dialogue"))
            or not sys.argv[1].isalnum()
        ):
            raise ValueError("Specify a trial suffix")
        OUT = ROOT / "publication" / sys.argv[1]
    test()
