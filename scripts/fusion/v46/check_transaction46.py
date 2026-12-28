"""Transaction-level follow-up. Run the same materials, keeping first attempts intact."""

from __future__ import annotations
import sys
from uuid import uuid4
from unittest.mock import patch

from atomic46 import AtomicLab, excluded
from paths46 import ROOT, read, save, lines, freeze, digest
from seal46 import check
from service46 import Lab
from runtime46 import Engine, Dual
from judge46 import load
from bench46 import existing, store, warm
from strict46 import assess
from ols46 import UNSUPPORTED

OUT = ROOT / "publication"


def run_single(lab, engine, command, scene, key, dest, *, restart=False):
    signature = digest([command, scene, key])
    if existing(dest, signature):
        return load(dest)
    sid = lab.start(scene)
    hook = Dual(lab, engine)
    request = uuid4().hex
    r = lab.turn(command, hook=hook, retry=True, request_id=request)
    r.update(route=hook.trace, id=key, public_file=str(lab.current.relative_to(ROOT)))
    assert not r["result"].get("executed")
    committed = read(lab.current)
    # The original Store still checks the original request fingerprint.
    duplicated = lab.turn(command, hook=Dual(lab, engine), retry=True, request_id=request)
    assert duplicated["idempotent_replay"] and not duplicated["commits"]
    assert read(lab.current) == committed and r["after"] == committed["scene"]
    assert duplicated["result"] == r["result"]
    if restart:
        root = lab.work
        lab.close()
        lab.__init__(root)
        lab.start(r["after"], sid=sid)
        prior = lab.svc.tasks.get(r["task_id"])
        assert prior["result"] == r["result"] and prior["terminal"]
        assert read(lab.current) == committed
        same = lab.turn(command, hook=Dual(lab, engine), retry=True, request_id=request)
        assert same["idempotent_replay"] and same["commits"] == 0
        engine.binder = type(engine.binder)(lab.svc.app, engine.names)
    if excluded(r["result"], r["commits"]):
        assert r["before"] == r["after"] and not r["commits"]
    r.update(restart_checked=restart, idempotent_check=True)
    store(dest, signature, r)
    lab.svc.app.sessions.pop(lab.sid, None)
    return r


def study(group):
    check()
    work = OUT / group
    lab = AtomicLab(work / "scratch")
    engine = Engine(lab.svc.app)
    warm(engine, lab, work)
    try:
        if group == "permissions":
            inputs = read(ROOT / "ols_policy/inputs.json")
        elif group == "scoped":
            inputs = []
            for row in lines(ROOT / "inputs/edits.jsonl"):
                parent = load(ROOT / "primary/edits/records" / (row["id"] + ".json"))
                if parent["route"]["lane"] == "edit":
                    inputs.append(dict(**row, before=parent["before"]))
        elif group == "negative":
            inputs = [
                dict(**row, before=read(ROOT / "inputs/scenes" / (row["scene"] + ".json")))
                for row in lines(ROOT / "inputs/negative.jsonl")
            ]
        elif group == "history":
            inputs = []
            for row in read(ROOT / "audit/history.json"):
                if row["policy_denial"] and row["lane"] != "diagnostic":
                    real = load(ROOT / row["proof"])
                    inputs.append(dict(**row, before=read(real["before_path"])))
        else:
            raise ValueError(group)
        result = []
        for i, row in enumerate(inputs, 1):
            tag = row["id"]
            path = work / "records" / (tag + ".json")
            restart = (group == "negative" and row["group"] == "mixed_add") or (
                group == "permissions" and row["want"] == "deny"
            )
            rec = run_single(lab, engine, row["text"], row["before"], tag, path, restart=restart)
            state = read(ROOT / rec["public_file"])
            check_ok = True
            if group == "permissions":
                check_ok = assess(rec, row["want"])
            elif group == "scoped":
                prev = load(ROOT / "primary/edits/records" / (tag + ".json"))
                check_ok = bool(
                    rec["route"]["lane"] == "edit"
                    and rec["commits"] == 1
                    and not rec["model_calls"]
                    and rec["route"]["plan"] == prev["route"]["plan"]
                    and rec["after"]["objects"] == prev["after"]["objects"]
                )
            elif group == "history":
                check_ok = bool(rec["before"] == rec["after"] and not rec["commits"])
            elif group == "negative":
                if row["want"]["unchanged"]:
                    check_ok = rec["before"] == rec["after"] and not rec["commits"]
                if rec["result"].get("error"):
                    check_ok = check_ok and rec["before"] == rec["after"] and not rec["commits"]
            assert state["scene"] == rec["after"] and rec["published_revision"] <= 1
            result.append(
                dict(
                    id=tag,
                    group=group,
                    text=row["text"],
                    passed=check_ok,
                    published=rec["commits"],
                    staged=rec["staged_writes"],
                    lane=rec["route"]["lane"],
                    unchanged=rec["before"] == rec["after"],
                    aborted=rec["aborted"],
                    new_revision=state["revision"],
                    reason=(rec["result"].get("error") or {}).get("code") or rec["result"].get("outcome"),
                    restart=rec["restart_checked"],
                    ms=rec["ms"],
                    proof=str(path.relative_to(ROOT)),
                )
            )
            if i % 10 == 0 or not check_ok or restart:
                print(group, i, tag, check_ok, result[-1]["reason"], result[-1]["published"], flush=True)
        freeze(work / "summary.json", result)
        print(group, len(result), sum(r["passed"] for r in result), flush=True)
    finally:
        engine.close()
        lab.close()


def simulated_failure():
    """Exercise crash guards and session restoration around real edits, with a fault injected after preparation."""
    lab = AtomicLab(OUT / "fault_injection" / uuid4().hex)
    engine = Engine(lab.svc.app)
    raw = Lab.turn
    try:
        scene = read(ROOT / "inputs/scenes/table.json")
        sid = lab.start(scene)
        data = [
            load(ROOT / "primary/edits/records" / (i["id"] + ".json"))
            for i in lines(ROOT / "inputs/edits.jsonl")
            if i["scene"] == "table"
        ]
        chosen = [r for r in data if r["route"]["lane"] == "edit" and r["route"].get("operation") == "add"]
        row1, row2 = chosen[:2]
        first = lab.turn(row1["text"], hook=Dual(lab, engine), retry=True)
        assert first["commits"] == 1 and not first["model_calls"]
        initial = read(lab.current)
        checkpoint = lab.svc.output / sid / "session_state.json"
        prior = checkpoint.read_bytes()

        def fault(self, *args, **kwargs):
            r = raw(self, *args, **kwargs)
            assert r["commits"] == 1 and r["after"] != r["before"]
            assert not r["model_calls"]
            assert read(lab.current) == initial
            r["result"].update(outcome="failed", error=dict(code=UNSUPPORTED))
            return r

        uid = uuid4().hex
        with patch.object(Lab, "turn", fault):
            r = lab.turn(row2["text"], hook=Dual(lab, engine), retry=True, request_id=uid)
        assert read(lab.current) == initial and r["before"] == r["after"] and r["commits"] == 0
        assert r["staged_writes"] == 1 and r["aborted"] and checkpoint.read_bytes() == prior
        work = lab.work
        lab.close()
        lab = AtomicLab(work)
        lab.start(initial["scene"], sid=sid)
        engine.binder = type(engine.binder)(lab.svc.app, engine.names)
        replay = lab.turn(row2["text"], request_id=uid)
        assert replay["idempotent_replay"] and replay["result"] == r["result"]
        try:
            lab.turn(row1["text"], request_id=uid)
        except ValueError as e:
            assert str(e) == "idempotency_conflict"
        else:
            raise AssertionError("request_mismatch")
        # Successful retry with a genuinely new key cannot reference the discarded object.
        added = lab.turn(row2["text"], hook=Dual(lab, engine), retry=True)
        assert added["commits"] == 1 and not added["model_calls"] and added["before"] == initial["scene"]
        assert read(lab.current)["revision"] == 2
        save(
            OUT / "injection.json",
            dict(
                input1=first,
                input2=r,
                input3=added,
                restart=True,
                preserved=True,
                checkpoint_identical=True,
                conflict_rejected=True,
                idempotent=True,
                disclaimer="Synthetic post-stage rejection, actual JEV/Stanza and editor. Not a primary trial.",
            ),
        )
        print("injection ok", r["result"]["error"])
    finally:
        engine.close()
        lab.close()


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        if arg == "fault":
            simulated_failure()
        else:
            study(arg)
