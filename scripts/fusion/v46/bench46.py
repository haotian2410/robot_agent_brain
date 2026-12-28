"""Sealed offline runner. The fast module never sees the oracle or a case identifier."""

import argparse
import time
from collections import Counter
from paths46 import ROOT, B, read, digest, save, lines, ms
from service46 import Lab
from runtime46 import Engine, Dual, reason
from seal46 import check
from slots46 import Abstain
from protocol45 import observation, mock_clear
from robot_agent_brain.web.protocol import validate_web_scene


def existing(path, key):
    if not path.exists():
        return False
    x = read(path)
    if x["key"] != key or x["sha"] != digest(x["record"]):
        raise ValueError(str(path))
    return True


def store(path, key, r):
    if path.exists():
        raise RuntimeError("immutable output " + str(path))
    save(path, dict(key=key, record=r, sha=digest(r)))


def warm(engine, lab, work):
    for i in [0, 12, 1, 13]:
        case = lines(ROOT / "development/development.jsonl")[i]
        trace = {}
        engine.parse(case["text"], trace)
        trace.update(text=case["text"])
        save(work / "warmup" / f"{time.monotonic_ns()}.json", trace)


def forced(engine, scene, text, op):
    trace = {"lane": "full", "operation": op}
    before = scene.raw_document()
    doc = before
    t = time.perf_counter()
    try:
        g, tokens = engine.parse(text, trace, forced=op)
        turn, fence, doc = engine.edit(text, g["operation"], tokens, scene, trace)
        trace.update(lane="edit")
    except (Abstain, ValueError, LookupError) as e:
        trace.update(reason=reason(e), detail=str(e)[:300])
        if reason(e) == "capability_recolor_unsupported":
            trace["lane"] = "diagnostic"
    return dict(
        text=text,
        before=before,
        after=doc,
        ms=ms(t),
        route=trace,
        model_calls=[],
        commits=0,
        private_preview=True,
    )


def initial(root, group):
    work = root / group
    return work, Lab(work / "scratch")


def bench(root, group, oracle=False):
    work, lab = initial(root, group)
    engine = Engine(lab.svc.app)
    warm(engine, lab, work)
    data = lines(ROOT / "inputs" / ((group if not oracle else "edits") + ".jsonl"))
    counter = Counter()
    for j, row in enumerate(data, 1):
        text = row["text"]
        doc = read(ROOT / "inputs/scenes" / (row["scene"] + ".json"))
        path = work / "records" / (row["id"] + ".json")
        key = digest([text, doc, group])
        if existing(path, key):
            continue
        if oracle:
            r = forced(engine, validate_web_scene(doc), text, row["want"]["operation"])
        else:
            lab.start(doc)
            hook = Dual(lab, engine)
            r = lab.turn(text, hook=hook, retry=True)
            r["route"] = hook.trace
            lab.svc.app.sessions.pop(lab.sid, None)
        r["id"] = row["id"]
        store(path, key, r)
        counter[r["route"]["lane"]] += 1
        if j % 10 == 0:
            print(group, j, dict(counter), flush=True)
        if not oracle:
            if r["route"]["attempts"] != 1:
                raise AssertionError(("not in dual entry", row["id"]))
            if (r["result"].get("error") or {}).get("code") in (
                "gateway_transport_error",
                "router_unavailable",
                "provider_unavailable",
            ):
                raise RuntimeError("service interrupted; retain first result " + str(path))
    engine.close()
    lab.close()


def candidate(engine, gate, tokens, obs, arms, text, scene_path):
    log = {"gate": gate, "semantic_ms": 0}
    op = (
        gate.get("authorized")
        if "lane" not in gate
        else (gate["operation"] if gate["lane"] == "robot" else "standard")
    )
    if op == "standard":
        log.update(reason=gate.get("reason") or gate.get("guard") or "not_authorized")
        return log
    try:
        engine.robot(text, op, tokens, obs, arms, log, mock_clear(obs, arms), scene_path=scene_path)
    except (Abstain, ValueError, LookupError) as e:
        log.update(reason=reason(e), detail=str(e)[:200])
    return log


def robot(root):
    work, lab = initial(root, "robot")
    engine = Engine(lab.svc.app)
    warm(engine, lab, work)
    for j, row in enumerate(lines(B / "robot.jsonl"), 1):
        data = row["modes"]["sim_truth"]
        obs = observation("sim_truth", data)
        if not data.get("scene_path"):
            raise AssertionError("missing source")
        path = work / "records" / (row["id"] + ".json")
        text = row["text"]
        key = digest([text, obs, data["arms"]])
        if existing(path, key):
            continue
        trace = {}
        t = time.perf_counter()
        try:
            g, tokens = engine.parse(text, trace, compare=True)
            for v, field in [("v46", "gate"), ("v45", "old_gate")]:
                # Strictly paired; the vector and UD parse are the only shared computations.
                trace[v] = candidate(
                    engine, trace[field], tokens, obs, data["arms"], text, data["scene_path"]
                )
        except Abstain as exc:
            trace.update(v46={"reason": reason(exc)}, v45={"reason": reason(exc)})
        r = dict(
            id=row["id"],
            text=text,
            route=trace,
            ms=ms(t),
            obs=obs,
            source=data["scene_path"],
            arms=data["arms"],
            preview_only=True,
            model_calls=[],
            commits=0,
        )
        store(path, key, r)
        if j % 25 == 0:
            print("robot-pair", j, flush=True)
    engine.close()
    lab.close()


def memory(root):
    work, lab = initial(root, "memory")
    engine = Engine(lab.svc.app)
    warm(engine, lab, work)
    for j, row in enumerate(lines(ROOT / "inputs/memory.jsonl"), 1):
        scene = read(ROOT / "inputs/scenes" / (row["scene"] + ".json"))
        key = digest([row["steps"], scene, row["new_task"], row["restart"]])
        path = work / "records" / (row["id"] + ".json")
        if existing(path, key):
            continue
        lab.start(scene)
        turns = []
        for i, text in enumerate(row["steps"]):
            if i and row["restart"]:
                sid = lab.sid
                snapshot = lab.world.world()
                lab.close()
                lab = Lab(work / "scratch")
                lab.start(snapshot, sid=sid)
                if lab.sid != sid:
                    raise RuntimeError("session was not restored")
                engine.binder = type(engine.binder)(lab.svc.app, engine.names)
            h = Dual(lab, engine)
            r = lab.turn(text, hook=h, new=row["new_task"] and i > 0, retry=True)
            r.update(route=h.trace)
            turns.append(r)
            save(work / "checkpoints" / f"{row['id']}-{r['task_id']}.json", r)
        store(path, key, dict(id=row["id"], turns=turns))
        lab.svc.app.sessions.pop(lab.sid, None)
        print("memory", j, [(r["route"]["lane"], r["commits"]) for r in turns], flush=True)
    engine.close()
    lab.close()


def run(base, groups):
    check()
    for group in groups:
        if group == "robot":
            robot(base)
        elif group == "memory":
            memory(base)
        elif group in ("edits", "boundaries", "negative", "oracle"):
            bench(base, group, oracle=group == "oracle")
        else:
            raise ValueError(group)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("groups", nargs="+")
    ap.add_argument("--tag", default="primary")
    a = ap.parse_args()
    if not a.tag.replace("-", "").isalnum():
        raise ValueError("run id")
    run(ROOT / a.tag, a.groups)
