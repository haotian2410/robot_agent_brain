"""User-facing checks with a public scene checkpoint. Not training or tuning data."""

from pathlib import Path

from atomic46 import AtomicLab
from bench46 import warm
from check_transaction46 import run_single
from fixtures46 import Fixtures
from judge46 import Judge
from ols46 import UNSUPPORTED
from paths46 import ROOT, read, save, freeze, digest
from review46 import issue, routes, reads
from runtime46 import Engine
from scope_review46 import preview_errors, move_errors
from walkthrough46 import delta

OUT = ROOT / "examples"


def prepare():
    fx = Fixtures()
    fx.directory = OUT / "scenes"
    try:
        empty = read(ROOT / "inputs/scenes/empty.json")

        def site(*pairs):
            key = fx.make(*pairs)
            return read(fx.directory / (key + ".json"))

        apple = site((1, "center", None))
        pair = site((1, "left_half", None), (2, "right_half", None))
        two = site((1, "right_half", "red"), (1, "left_half", "red"))
        # Preexisting painted mugs are historic imports. The experiment may
        # inspect/filter them but must not introduce *new* color overrides.
        mug = read(ROOT / "ols_policy/inputs.json")[0]["before"]
        red = read(ROOT / "ols_policy/inputs.json")[8]["before"]
        red_apple = site((1, "center", "red"))
        bowl = site((1, "right_half", None), (36, "center", None))
        basket = site((1, "left_half", None), (12, "right_half", None))
        return [
            (text, doc, dict(operation=op, **intent))
            for text, doc, op, intent in [
                ("增加一个苹果", empty, "add", dict(asset=1)),
                ("加一个蓝色的苹果", empty, "add", dict(asset=1, color="#0000FF")),
                ("在桌子右上角增加一把螺丝刀", empty, "add", dict(asset=7, region="right_front")),
                ("在苹果左边增加一根香蕉", apple, "add", dict(asset=2, relation="left_of", reference=8)),
                ("删除桌上的香蕉", pair, "remove", dict(object_id=9)),
                ("删除左边的红色苹果", two, "remove", dict(object_id=9)),
                ("把苹果改成蓝色", apple, "update_properties", dict(object_id=8, color="#0000FF")),
                ("把红色的杯子改成绿色", red, "deny", {}),
                ("把杯子改成 #3366CC", mug, "deny", {}),
                ("在红色苹果的左边增加一个蓝色杯子", red_apple, "deny", {}),
                (
                    "在红色苹果的左边增加一个蓝色香蕉",
                    red_apple,
                    "add",
                    dict(asset=2, color="#0000FF", relation="left_of", reference=8),
                ),
                ("把苹果改成 #3366CC", apple, "update_properties", dict(object_id=8, color="#3366CC")),
                ("把苹果移到碗左边", bowl, "move", dict(object_id=8, reference=9, relation="left_of")),
                (
                    "用机械臂把苹果移到碗左边",
                    bowl,
                    "PickAndPlace",
                    dict(object_id=8, reference=9, relation="left_of"),
                ),
                (
                    "把苹果放到碗左边",
                    bowl,
                    "PickAndPlace",
                    dict(object_id=8, reference=9, relation="left_of"),
                ),
                (
                    "把苹果放进篮子里",
                    basket,
                    "PickAndPlace",
                    dict(object_id=8, reference=9, relation="inside"),
                ),
                (
                    "在篮子旁边新增一个苹果",
                    site((12, "center", None)),
                    "add",
                    dict(asset=1, reference=8, relation="near"),
                ),
                ("不要删除苹果", apple, "preserve", {}),
                ("删除苹果了吗", apple, "preserve", {}),
                ("删除苹果", two, "ask", {}),
            ]
        ]
    finally:
        fx.close()


def inputs():
    path = OUT / "inputs.json"
    if not path.is_file():
        cases = [dict(id=f"S{i:02}", text=t, before=d, want=w) for i, (t, d, w) in enumerate(prepare(), 1)]
        freeze(path, cases)
        freeze(OUT / "integrity.json", {"digest": digest(cases)})
    cases = read(path)
    assert digest(cases) == read(OUT / "integrity.json")["digest"]
    return cases


def judge_record(test, rec, judge, proof):
    task = test["want"]
    op = task["operation"]
    before = rec["before"]
    after = rec["after"]
    trace = rec["route"]
    status = issue(rec)
    files = rec["result"].get("_artifact_paths", {})
    commands = read(Path(files["commands"]))["commands"] if files.get("commands") else []
    change = delta(before, after)
    change["modified"] = change.pop("changed")
    details = dict(
        id=test["id"],
        text=test["text"],
        want=task,
        lane=trace["lane"],
        routes=routes(rec),
        reason=trace.get("reason"),
        status=status,
        reply=rec["result"].get("reply"),
        gen=len(reads(rec)),
        version_before=before["scene_version"],
        version_after=after["scene_version"],
        commits=rec["commits"],
        change=change,
        commands=commands,
        unchanged=before == after,
        restart=rec["restart_checked"],
        proof=str(proof.relative_to(ROOT)),
        plan=trace.get("bound"),
    )
    if op in ("preserve", "deny", "ask"):
        errors = [] if before == after and not rec["commits"] and not commands else ["unexpected_change"]
        if op == "deny" and status != UNSUPPORTED:
            errors.append("capability_diagnostic")
        if op == "ask" and rec["result"].get("outcome") != "clarification_required":
            errors.append("ambiguity_not_reported")
    elif op == "PickAndPlace":
        errors = preview_errors(details)
    elif op == "move":
        errors = move_errors(details, rec, judge)
        if trace["lane"] != "full":
            errors.append("nonstandard_move")
    else:
        result = judge.compare(before, after, task, rec)
        details["geometry"] = result["info"]
        errors = result["errors"]
    if op != "PickAndPlace" and commands:
        errors.append("unexpected_robot_preview")
    details.update(errors=errors, passed=not errors)
    return details


def run():
    samples = inputs()
    judge = Judge()
    lab = AtomicLab(OUT / "scratch")
    engine = Engine(lab.svc.app)
    results = []
    try:
        warm(engine, lab, OUT)
        for item in samples:
            key = item["id"]
            dest = OUT / "records" / (key + ".json")
            r = run_single(
                lab,
                engine,
                item["text"],
                item["before"],
                key,
                dest,
                restart=item["want"]["operation"] == "deny",
            )
            audit = judge_record(item, r, judge, dest)
            print(key, item["text"], audit["lane"], audit["status"], audit["errors"], flush=True)
            results.append(audit)
        save(OUT / "results.json", results)
    finally:
        engine.close()
        lab.close()
        judge.lab.close()


if __name__ == "__main__":
    import sys

    if "prepare" in sys.argv:
        print(len(inputs()))
    else:
        run()
