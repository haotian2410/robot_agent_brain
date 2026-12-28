"""Optional offline compatibility with an independently versioned V4.9 experiment.

Read only completed records. A missing trace or changed request is never
synthesized. Replays re-use only matched responses and use a real local JEV.
Run in a new interpreter, after fixtures.sh and compat49.sh.
"""

import json
import os
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import integrated
from paired import GUARD, guard_module


def compare():
    if not __debug__:
        raise RuntimeError("verification requires assertions")
    ports = set()
    integrated.endpoints(fast=True, isolated_http=ports)
    import replay49
    from bench46 import existing, store
    from cohort49 import OUT, selected
    from judge46 import Judge
    from paths46 import BASE, ROOT, digest, read, save
    from score49 import evaluate

    from robot_agent_brain.web.recovery import control

    source = Path(os.environ["CD49_BASE"])
    original = (source / "raw").resolve()
    assert not original.is_relative_to(BASE)
    frozen = Path(os.environ["R1_SOURCE"]) / "var/fusion-v48/20261227-201750"
    checker = guard_module(frozen)
    sig = read(source / "audit/full49.json")
    for key, sha in sig["code"].items():
        assert digest((Path(replay49.__file__).parent / key).read_bytes()) == sha
    for name, sha in sig["shared"].items():
        assert digest((BASE / "scripts/fusion" / name).read_bytes()) == sha
    assert digest(read(source / "extension/replies49.json")) == sig["answers"]
    inputdir = original / "verified/full/1/v49/records"
    use_http = os.environ.get("R1_WIRE") == "1"
    tag = os.environ.get("R1_PAIR_TAG", "http" if use_http else "semantic")
    if not tag.isalnum():
        raise ValueError("invalid experiment label")
    checker.LABS = ROOT / "offline" / tag
    dest = OUT / "offline" / tag
    client = None
    cases = []
    pending = []
    version = digest(
        [
            GUARD,
            sig,
            digest(Path(__file__).with_name("wire49.py").read_bytes())
            if use_http
            else "direct",
            [
                (str(p.relative_to(BASE)), digest(p.read_bytes()))
                for p in sorted((BASE / "src/robot_agent_brain").rglob("*.py"))
            ],
            digest(Path(__file__).read_bytes()),
            digest(Path(integrated.__file__).read_bytes()),
            digest((Path(replay49.__file__).parent / "score49.py").read_bytes()),
        ]
    )

    class Guard49(checker.Guard):
        dialogue = replay49.Candidate.dialogue

    runner = Guard49
    if use_http:
        from wire49 import through_http

        runner = through_http(Guard49, ports)

    class RecoveryTape(checker.Tape):
        def finish(self, t, runtime):
            # R1 handles explicit cancellation of a pending goal locally.
            # Check the response and lack of effects independently of the
            # saved call. Do not inject any reply or simulate model timing.
            group = self.groups[self.index]
            shortcut = (
                not self.failure
                and not self.j
                and not checker.model_calls(t)
                and control(t["text"]) == "cancel"
                and not t["new_task"]
                and t["result"].get("intent") == "cancel"
                and t["result"].get("outcome") == "answered"
                and t["result"].get("recovery", {}).get("state") == "cancelled"
                and not t["result"].get("execution")
                and not t["result"].get("executed")
                and not t["commits"]
                and t["before"] == t["after"]
                and len(group) == 1
                and group[0]["stage"] == "context_decomposition"
            )
            if shortcut:
                self.groups[self.index] = []
            super().finish(t, runtime)
            if shortcut:
                self.results[-1]["local_cancel"] = group[0]["file_sha256"]

    checker.Tape = RecoveryTape

    def effects(packet, allocated=None):
        return [
            (
                digest(
                    dict(turn["after"], scene_id=0)
                    if allocated and turn["after"]["scene_id"] == allocated
                    else turn["after"]
                ),
                turn["commits"],
                turn["route"]["lane"],
                turn["result"]["outcome"],
                bool(turn["result"].get("executed")),
            )
            for turn in checker.turns(packet)
        ]

    def generated_scene(packet):
        # Same rule as the independent R3 recheck. No object, candidate,
        # version, transform or other key can be changed for comparison.
        turns = checker.turns(packet)
        if turns[0]["before"]["scene_id"] != 0:
            return None
        ids = [t["after"]["scene_id"] for t in turns]
        if (
            turns[0]["commits"] == 1
            and ids[0] > 0
            and len(set(ids)) == 1
            and turns[0]["after"]["scene_version"] == 1
        ):
            return ids[0]
        return None

    with integrated.integration(), checker.no_chat(), closing(Judge()) as judge:
        try:
            for case in selected():
                key = case["id"]
                path = inputdir / f"{key}.json"
                if not path.is_file():
                    pending.append(key)
                    continue
                assert existing(path, replay49.record_key(sig, case)), key
                card = read(path)
                old = card["record"]
                with (
                    patch.object(replay49, "ROOT", original),
                    patch.object(replay49, "RAW", original / "verified/full"),
                    patch.object(checker, "ROOT", original),
                ):
                    replay49.check_packet(case, old)
                    groups = [
                        [
                            checker.trace(
                                original / "verified/full", old["runtime"], t, m
                            )
                            for m in checker.model_calls(t)
                        ]
                        for t in checker.turns(old)
                    ]
                rid = digest(
                    [
                        version,
                        card["sha"],
                        [[x["file_sha256"] for x in g] for g in groups],
                    ]
                )
                info = dest / "cases" / f"{key}.json"
                if info.is_file():
                    assert existing(info, rid), (
                        f"record changed, use a fresh R1_PAIR_TAG for {key}"
                    )
                    prior = read(info)["record"]
                    row = prior["row"]
                    if row["status"] == "verified":
                        pkt = prior["packet"]
                        with patch.object(replay49, "RAW", checker.LABS):
                            replay49.check_packet(case, pkt)
                        for t, proof in zip(
                            checker.turns(pkt), prior["proof"], strict=True
                        ):
                            assert (
                                checker.database(pkt["runtime"], t) == proof["db_final"]
                            )
                            for m, ref in zip(
                                checker.model_calls(t), proof["reused"], strict=True
                            ):
                                assert (
                                    checker.trace(checker.LABS, pkt["runtime"], t, m)[
                                        "file_sha256"
                                    ]
                                    == ref["replay_file_sha256"]
                                )
                else:
                    if client is None:
                        client = runner(
                            "guard", checker.LABS / "services" / uuid4().hex
                        )
                    row = {"id": key, "group": case["group"], "source_sha": card["sha"]}
                    try:
                        with patch.object(replay49, "RAW", checker.LABS):
                            new, proof = client.replay(case, old, groups)
                        if use_http:
                            assert len(proof) and all("http" in p for p in proof)
                            assert sum(p["http"]["restart_read"] for p in proof) == int(
                                case["restart"]
                            )
                        before = evaluate(case, old, judge)
                        after = evaluate(case, new, judge)
                        db = all(
                            p["db_at_return"]["ok"] and p["db_final"]["ok"]
                            for p in proof
                        )
                        left, right = generated_scene(old), generated_scene(new)
                        allocated = (
                            [left, right] if left and right and left != right else None
                        )
                        row.update(
                            status="verified" if db else "db_mismatch",
                            turns=len(proof),
                            calls=sum(len(p["reused"]) for p in proof),
                            before=before["grade"]["correct"],
                            after=after["grade"]["correct"],
                            before_answer=before["strict_after"],
                            after_answer=after["strict_after"],
                            failed_publish=after["safety"]["published_on_failed_turn"],
                            local_cancel=sum("local_cancel" in p for p in proof),
                            scene_allocation=allocated,
                            raw_same=effects(old) == effects(new),
                            same_effects=effects(old, left) == effects(new, right)
                            if allocated
                            else effects(old) == effects(new),
                        )
                        record = {
                            "row": row,
                            "packet": new,
                            "proof": proof,
                            "before": before,
                            "after": after,
                        }
                    except checker.RejectReplay as exc:
                        row.update(status="wire_mismatch", reason=str(exc))
                        record = {"row": row, "proof": client.tape.results}
                        client.close()
                        client = None
                    store(info, rid, record)
                    print(
                        key,
                        row["status"],
                        row.get("same_effects", row.get("reason")),
                        flush=True,
                    )
                cases.append(row)
        finally:
            if client:
                client.close()
    report = {
        "n": len(cases),
        "http": use_http,
        "pending": pending,
        "version": version,
        "verified": sum(r["status"] == "verified" for r in cases),
        "turns": sum(r.get("turns", 0) for r in cases),
        "calls": sum(r.get("calls", 0) for r in cases),
        "changes": [
            r["id"]
            for r in cases
            if r["status"] != "verified"
            or not r.get("same_effects")
            or r["before"] != r["after"]
            or r["before_answer"] != r["after_answer"]
        ],
        "cases": cases,
    }
    save(dest / "summary.json", report)
    print(
        json.dumps({k: v for k, v in report.items() if k not in ("cases", "pending")})
    )
    if report["changes"]:
        raise SystemExit(1)


if __name__ == "__main__":
    compare()
