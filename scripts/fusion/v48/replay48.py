"""V4.8 single-policy, resumable local simulation. Source v48/env.sh first.

Shards are separate processes with separate service directories. They share
immutable fixture, OLS, classification and answer snapshots only.
"""

from __future__ import annotations

import argparse
import fcntl
import os
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from bench46 import existing, store
from cohort48 import ORIG, OUT, REPLIES, follow_up, freeze_answers, selected
from extension47 import grade
from guard_r3 import WithEvidence
from lock_r3 import checked
from paths46 import ROOT, digest, freeze, ms, read
from replay47 import Client
from review46 import issue, reads

HERE = Path(__file__).resolve().parent
RAW = ROOT / "verified/full"
RECORDS = RAW / "1/v48/records"
LOCK = OUT / "audit/full48.json"
CD = "context_decomposition"


def signature(workers):
    files = [f for f in HERE.glob("*.py") if not f.name.startswith(("test_", "score", "fastreg"))]
    if not (HERE / "policy48.py").is_file():
        raise RuntimeError("policy48.py is not ready")
    return {
        "r3": checked(),
        "answers": digest(read(REPLIES)),
        "workers": workers,
        "code": {p.name: digest(p.read_bytes()) for p in files},
        "shared": {
            f: digest((HERE.parent / "v47" / f).read_bytes())
            for f in ("replay47.py", "extension47.py", "policy47.py")
        },
    }


def record_key(sig, row):
    return digest([sig, row, "v48"])


def validate(t, expected_before, sid):
    assert t["fresh"] and t["dup_ok"] and t["retry_checked"]
    assert t["session"] == sid and not t["result"].get("executed")
    assert t["before"] == expected_before
    assert t["commits"] in (0, 1) and (t["commits"] or t["before"] == t["after"])
    if t["route"]["lane"] in ("edit", "robot"):
        assert not reads(t)
    count = t["model_calls"].count(CD)
    assert count <= 1, t["model_calls"]
    if count:
        assert t["route"]["context47"]["calls"] == 1


def check_packet(row, packet):
    pair, extra = packet["turns"], packet["extra"]
    assert len(pair) == 2 and packet["restarted"] == row["restart"]
    ask = follow_up(row, pair, grade(row, pair))
    assert packet["follow"] == ask and (ask is None) == (extra is None)
    expected = row["steps"] + ([ask["answer"]] if ask else [])
    actual = pair + ([extra] if extra else [])
    sid = packet["session"]
    requests = set()
    before = row["scene"]
    public = ROOT / packet["public"]
    assert public.resolve().is_relative_to(RAW.resolve())
    for i, (t, text) in enumerate(zip(actual, expected, strict=True)):
        validate(t, before, sid)
        assert t["text"] == text and t["new_task"] == (i == 1 and row["new_task"])
        assert t["request"] not in requests
        requests.add(t["request"])
        receipt = read(public.parent / "requests" / digest(t["request"]) / "receipt.json")
        for name in ("text", "session", "request", "before", "after", "commits", "new_task", "result"):
            assert receipt[name] == t[name], (row["id"], i, name)
        before = t["after"]
    assert read(public)["scene"] == before


class Candidate(Client):
    """Reuse the V4.7 local client, restart and warmup. No baseline re-execution."""

    def measure(self, text, new, sid, before):
        hook = WithEvidence(self.lab, self.engine)
        kw = {"new": new, "request_id": uuid4().hex}
        begin = perf_counter()
        t = self.lab.turn(text, hook=hook, retry=True, **kw)
        t.update(route=hook.trace, receipt_ms=ms(begin))
        assert t["after"] == read(self.lab.current)["scene"]
        duplicate = self.lab.turn(text, **kw)
        assert (
            duplicate["idempotent_replay"] and not duplicate["commits"] and duplicate["result"] == t["result"]
        )
        t["dup_ok"] = True
        validate(t, before, sid)
        return t

    def dialogue(self, row):
        from policy48 import activate

        # The same user, same memory store, original order and original new_task
        # flag. The optional third request always continues, never starts fresh.
        with activate():
            sid = self.lab.start(row["scene"])
            first = self.measure(row["steps"][0], False, sid, row["scene"])
            if row["restart"]:
                self.restart()
            second = self.measure(row["steps"][1], row["new_task"], sid, first["after"])
            pair = [first, second]
            ask = follow_up(row, pair, grade(row, pair))
            extra = self.measure(ask["answer"], False, sid, second["after"]) if ask else None
        packet = {
            "public": str(self.lab.current.relative_to(ROOT)),
            "session": sid,
            "runtime": str(self.lab.work.relative_to(ROOT)),
            "turns": pair,
            "restarted": row["restart"],
            "follow": ask,
            "extra": extra,
        }
        check_packet(row, packet)
        self.lab.svc.app.sessions.pop(sid, None)
        return packet


def run(workers=2, shard=0):
    if not (workers > 0 and 0 <= shard < workers):
        raise ValueError("shard must be in range(workers)")
    if not __debug__:
        raise RuntimeError("verification requires assertions")
    assert OUT.resolve() != ORIG.resolve() and (OUT / "raw").resolve() == ROOT.resolve()
    assert Path(os.environ["D"]).resolve() == HERE
    freeze_answers()
    sig = signature(workers)
    freeze(LOCK, sig)
    root = RAW / "services" / str(shard) / "v48"
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".replay.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client = None
        try:
            for i, row in enumerate(selected()):
                if i % workers != shard:
                    continue
                k = row["id"]
                path = RECORDS / (k + ".json")
                key = record_key(sig, row)
                if existing(path, key):
                    check_packet(row, read(path)["record"])
                    print(shard, k, "verified, skipped", flush=True)
                    continue
                if client is None:
                    client = Candidate("v48", root)
                pkt = client.dialogue(row)
                store(path, key, pkt)
                for t in pkt["turns"] + ([pkt["extra"]] if pkt["extra"] else []):
                    print(
                        shard,
                        k,
                        t["route"]["lane"],
                        issue(t),
                        t["commits"],
                        round(t["ms"]),
                        t["text"],
                        flush=True,
                    )
                    if issue(t) in {"gateway_transport_error", "router_unavailable", "provider_unavailable"}:
                        raise RuntimeError("service interrupted, preserved " + str(path))
        finally:
            if client is not None:
                client.close()


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--workers", type=int, default=2)
    cli.add_argument("--shard", type=int, required=True)
    run(**vars(cli.parse_args()))
