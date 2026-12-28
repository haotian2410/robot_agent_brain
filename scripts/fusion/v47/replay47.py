"""Paired AB/BA replay. Single-threaded. No grading, task labels or test ids in policy."""

import argparse
import os
from contextlib import nullcontext
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from bench46 import existing, store, warm
from fastedit_r3 import FastEdit
from guard_r3 import LocalLab, WithEvidence
from lock_r3 import checked, dataset
from paths46 import ROOT, digest, freeze, lines, ms, read
from policy47 import activate
from review46 import issue, reads

OUT = Path(os.environ["W"])
CASE_ROOT = ROOT / "verified"
SIX = ("M031", "M034", "M035", "U006", "U007", "U008")
ARMS = ("r3", "v47")


def cases(extended):
    original = lines(ROOT / "inputs/memory.jsonl") + dataset("transitions")
    for c in original:
        c["scene"] = read(ROOT / "inputs/scenes" / (c["scene"] + ".json"))
    if not extended:
        return [q for q in original if q["id"] in SIX]
    extra = read(OUT / "extension/cases.json")
    assert len(original) == 50 and len(extra) == 150
    result = original + extra
    assert len({tuple(c["steps"]) for c in result}) == 200
    assert len({c["id"] for c in result}) == 200
    return result


def folder(phase, trial, arm):
    return CASE_ROOT / phase / str(trial) / arm


class Client:
    def __init__(self, arm, root):
        self.arm = arm
        self.lab = LocalLab(root)
        self.engine = FastEdit(self.lab.svc.app)
        warm(self.engine, self.lab, root)

    def restart(self):
        sid, doc, work = self.lab.sid, self.lab.world.world(), self.lab.work
        self.lab.close()
        self.lab = LocalLab(work)
        assert self.lab.start(doc, sid=sid) == sid
        self.engine.binder = type(self.engine.binder)(
            self.lab.svc.app, self.engine.names
        )

    def close(self):
        self.engine.close()
        self.lab.close()

    def pair(self, row, phase, trial, signature):
        path = folder(phase, trial, self.arm) / "records" / (row["id"] + ".json")
        key = digest([signature, self.arm, phase, trial, row])
        if existing(path, key):
            return "cached"
        records = []
        with activate() if self.arm == "v47" else nullcontext():
            sid = self.lab.start(row["scene"])
            for n, text in enumerate(row["steps"]):
                if n and row.get("restart"):
                    self.restart()
                hook = WithEvidence(self.lab, self.engine)
                kw = {"new": bool(n and row.get("new_task")), "request_id": uuid4().hex}
                begin = perf_counter()
                t = self.lab.turn(text, hook=hook, retry=True, **kw)
                t.update(id=row["id"], route=hook.trace, receipt_ms=ms(begin))
                assert (
                    t["fresh"]
                    and t["session"] == sid
                    and not t["result"].get("executed")
                )
                assert t["after"] == read(self.lab.current)["scene"]
                assert t["before"] == (records[-1]["after"] if n else row["scene"])
                assert t["commits"] <= 1 and (t["commits"] or t["before"] == t["after"])
                if t["route"]["lane"] in ("edit", "robot"):
                    assert not reads(t)
                same = self.lab.turn(text, **kw)
                assert (
                    same["idempotent_replay"]
                    and not same["commits"]
                    and same["result"] == t["result"]
                )
                t["dup_ok"] = True
                records.append(t)
        store(
            path,
            key,
            {
                "public": str(self.lab.current.relative_to(ROOT)),
                "session": sid,
                "runtime": str(self.lab.work.relative_to(ROOT)),
                "turns": records,
            },
        )
        self.lab.svc.app.sessions.pop(sid, None)
        for t in records:
            if self.arm == "v47":
                assert t["model_calls"].count("context_decomposition") <= 1, t[
                    "model_calls"
                ]
                if "context_decomposition" in t["model_calls"]:
                    assert t["route"]["context47"]["calls"] == 1
            if (t["result"].get("error") or {}).get("code") in (
                "gateway_transport_error",
                "router_unavailable",
                "provider_unavailable",
            ):
                raise RuntimeError("service interrupted, record preserved " + str(path))
        return [
            (
                t["route"]["lane"],
                issue(t),
                t["commits"],
                round(t["ms"]),
                t["route"].get("context47", {}).get("decision"),
            )
            for t in records
        ]


def run(phase, shard, workers):
    inputs = cases(phase == "full")
    if phase == "full":
        assert len(list((CASE_ROOT / "six").glob("*/*/records/*.json"))) == 60
    else:
        assert len(inputs) == 6
    sig = {
        "r3": checked(),
        "policy": digest(Path(__file__).with_name("policy47.py").read_bytes()),
        "inputs": digest(inputs),
        "phase": phase,
        "workers": workers,
    }
    freeze(OUT / "audit" / (phase + ".json"), sig)
    clients = {
        a: Client(a, CASE_ROOT / phase / "services" / str(shard) / a) for a in ARMS
    }
    try:
        for trial in range(1, 6 if phase == "six" else 2):
            for i, c in enumerate(inputs):
                if i % workers != shard:
                    continue
                stats = {}
                for arm in ARMS if (trial + i) % 2 else reversed(ARMS):
                    stats[arm] = clients[arm].pair(c, phase, trial, sig)
                    print(phase, trial, i + 1, c["id"], arm, stats[arm], flush=True)
    finally:
        for client in clients.values():
            client.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=["six", "full"])
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--shard", type=int, default=0)
    args = p.parse_args()
    run(**vars(args))
