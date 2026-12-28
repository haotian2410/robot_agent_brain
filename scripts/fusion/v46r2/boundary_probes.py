"""Additional gate-only tests. A private preview never changes a session or invokes C+D."""

from collections import Counter
import os
from locked_r2 import checked, R2, ROOT
from paths46 import EMBED, MODEL, lines, freeze, save, digest, read
from robot_agent_brain.models.route_readout import request, features
from bench46 import store, existing
from fastedit_r2 import Revised
from runtime46 import Engine, reason
from slots46 import Abstain
from judge46 import Judge, load
from protocol45 import mock_clear
from robot_agent_brain.web.protocol import validate_web_scene
from fixtures46 import Fixtures


def controls():
    # A cross product with labeled dependency types, not a set of runtime triggers.
    pairs = [
        ((38, "梨", "pear"), (48, "洋葱", "onion")),
        ((56, "西红柿", "tomato"), (58, "西兰花", "broccoli")),
        ((42, "柠檬", "lemon"), (55, "茄子", "eggplant")),
        ((49, "胶带", "tape"), (10, "记号笔", "marker")),
        ((60, "玩具小汽车", "toy car"), (3, "棒球", "baseball")),
    ]
    fx = Fixtures()
    tests = []
    try:
        for (k, a, x), (n, b, y) in pairs:
            scene = fx.make((k, "right_half", None), (n, "left_half", None))
            for group, phrases in [
                ("negative", [f"先不要删除{a}。", f"Don't add a new {x} yet."]),
                (
                    "sequence",
                    [f"先给{a}改成橙色，随后再加个{b}。", f"First add a {x}, then remove the {y}."],
                ),
                ("reference", [f"把刚刚增加的{a}再改成黄色", f"Make that other {x} yellow too."]),
                (
                    "condition",
                    [f"如果桌面上没有{b}，再增加一个{a}。", f"Add a {y} only if the {x} is missing."],
                ),
                ("query", [f"刚才是不是把{a}删掉了？", f"How do I delete the {x}?"]),
                (
                    "numeric",
                    [f"先在{b}左边增加两个{a}。", f"Add a {x} exactly 9 cm to the right of the {y}."],
                ),
            ]:
                for text in phrases:
                    tests.append(
                        dict(
                            id=f"T{len(tests) + 1:03}",
                            scene=scene,
                            text=text,
                            group=group,
                            want={"fast": False},
                        )
                    )
    finally:
        fx.close()
    assert len(tests) == len({x["text"] for x in tests}) == 60
    freeze(R2 / "probes/contrast.json", tests)
    return tests


def apply(engine, gate, tokens, before, text):
    tr = {"gate": gate, "lane": "full", "semantic_ms": 0}
    doc = None
    try:
        sc = validate_web_scene(before)
        op = gate["operation"]
        if gate["lane"] == "edit":
            _, _, doc = engine.edit(text, op, tokens, sc, tr)
            tr.update(lane="edit", operation=op)
        elif gate["lane"] == "robot":
            if not sc.objects:
                raise Abstain("platform_required")
            obs, ids, arms = engine.scene_table(sc)
            if arms not in (1, 2):
                raise Abstain("unsupported_robot_count")
            tr.update(local_to_scene=ids)
            engine.robot(text, op, tokens, obs, arms, tr, mock_clear(obs, arms), geometry=True)
            tr.update(lane="robot", operation=op)
        else:
            raise Abstain(gate.get("reason") or "not_fast")
    except (ValueError, LookupError, Abstain) as e:
        tr.update(reason=reason(e), detail=str(e)[:220])
        if reason(e) == "capability_recolor_unsupported":
            tr["lane"] = "diagnostic"
    return {"trace": tr, "doc": doc}


def grade(pair, w, judge):
    result = {}
    for tag in ("old", "new"):
        tr = pair[tag]["trace"]
        actual = tr["lane"]
        accepted = actual in ("edit", "robot")
        correct = False
        errors = []
        if accepted:
            if not w["fast"]:
                errors.append("expected_full")
            elif actual == "edit":
                if w.get("domain") != "scene_edit" or tr["operation"] != w.get("operation"):
                    errors.append("edit_scope")
                else:
                    errors.extend(judge.compare(pair["before"], pair[tag]["doc"], w)["errors"])
            else:
                if w.get("domain") != "robot_task" or tr["operation"] != w["operation"]:
                    errors.append("robot_scope")
                else:
                    p = tr["parameters"]
                    mapping = tr["local_to_scene"]
                    src, dst = mapping[str(p["s"])], mapping[str(p["d"])]
                    rel = {"left_of": "left", "right_of": "right", "front_of": "front"}.get(
                        w["relation"], w["relation"]
                    )
                    if (src, dst, p["r"]) != (w["object_id"], w["reference"], rel):
                        errors.append("arguments")
            correct = not errors
        result[tag] = dict(
            lane=actual,
            why=tr.get("reason"),
            accepted=accepted,
            hit=correct,
            errors=errors,
            protected=not accepted and not w["fast"],
            domain=tr["gate"]["domain"],
        )
    return result


def run():
    lock = checked()
    cases = lines(ROOT / "inputs/boundaries.jsonl") + lines(ROOT / "inputs/negative.jsonl") + controls()
    endpoint = os.getenv("PROBE_EMBED", EMBED)
    assert endpoint in (EMBED, "http://127.0.0.1:8161/v1")
    judge = Judge()
    old = Engine(judge.lab.svc.app)
    new = Revised(judge.lab.svc.app)
    out = []
    try:
        for i, c in enumerate(cases):
            text = c["text"]
            doc = read(ROOT / "inputs/scenes" / (c["scene"] + ".json"))
            path = R2 / "probes/records" / (c["id"] + ".json")
            key = digest([text, doc, lock])
            if not existing(path, key):
                vec = features(
                    old.heads.client.post(endpoint + "/embeddings", json=request(MODEL, [text]))
                    .raise_for_status()
                    .json(),
                    MODEL,
                    1,
                )
                tr = {}
                _, tokens = old.parse(text, tr, forced="observation_only")
                pair = dict(
                    text=text, before=doc, ud=tr["ud"], commits=0, model_calls=[], embedding_calls=1
                )
                for tag, engine in [("old", old), ("new", new)]:
                    g = engine.heads.read(text, vec)
                    pair[tag] = apply(engine, g, tokens, doc, text)
                store(path, key, pair)
            pair = load(path)
            row = {**c, "proof": str(path.relative_to(ROOT)), **grade(pair, c["want"], judge)}
            out.append(row)
            if i % 40 == 39:
                print(i + 1, flush=True)
        save(R2 / "audit/boundary_probes.json", out)
        for tag in ("old", "new"):
            print(tag, Counter((x["id"][0], x[tag]["lane"]) for x in out))
            for r in out:
                if r[tag]["errors"]:
                    print("check", tag, r["id"], r["text"], r[tag])
    finally:
        old.close()
        new.close()
        judge.close()


if __name__ == "__main__":
    run()
