"""Diagnostic continuation after an unresolved frozen case. Does not regrade it.

Only the original turns use matching local responses. All extra turns use
the real isolated planning endpoint and the HTTP service. Run after live49.
"""

from __future__ import annotations

import json
import os
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import integrated
from paired import guard_module
from wire49 import through_http


def main():
    if not __debug__:
        raise RuntimeError("Checks require assertions")
    ports = set()
    integrated.endpoints(isolated_http=ports)
    import replay49
    from cohort49 import OUT, selected
    from extension47 import _grade_turn
    from paths46 import BASE, ROOT, read, save
    from policy49 import activate

    assert ROOT.is_relative_to(BASE) and (OUT / "raw").resolve() == ROOT
    frozen = Path(os.environ["R1_SOURCE"]) / "var/fusion-v48/20261227-201750"
    checker = guard_module(frozen)
    work = ROOT / "wire" / "remediation" / uuid4().hex
    checker.LABS = work
    work.mkdir(parents=True)
    print(work, flush=True)
    key = "V038"
    case = next(c for c in selected() if c["id"] == key)
    original = read(OUT / "wire/fresh/cases" / (key + ".json"))["record"]["packet"]
    groups = [
        [
            checker.trace(ROOT / "wire/fresh", original["runtime"], t, m)
            for m in checker.model_calls(t)
        ]
        for t in checker.turns(original)
    ]
    assert original["extra"] and original["extra"]["commits"] == 0

    class Followup(checker.Guard):
        dialogue = replay49.Candidate.dialogue

        def measure(self, *args):
            if hasattr(self, "tape"):
                return super().measure(*args)
            return replay49.Candidate.measure(self, *args)

    checks = {
        "clarify": [
            ("把左边的红色苹果改成绿色。", dict(op="paint", id=8, hex="#00FF00"))
        ],
        "cancel_then_replace": [
            ("取消。", dict(op="cancel")),
            ("把左边的红色苹果改成蓝色。", dict(op="paint", id=8, hex="#0000FF")),
        ],
    }
    client_type = through_http(Followup, ports)
    observations = []
    with integrated.integration(), patch.object(replay49, "RAW", work):
        for name, steps in checks.items():
            with closing(client_type("guard", work / name)) as client:
                with checker.no_chat():
                    snapshot, proof = client.replay(case, original, groups)
                assert all(t["db_final"]["ok"] for t in proof)
                assert all(
                    a["after"] == b["after"] and a["commits"] == b["commits"]
                    for a, b in zip(
                        checker.turns(snapshot), checker.turns(original), strict=True
                    )
                )
                del client.tape
                client.exchanges = []
                client.restart()
                before = snapshot["extra"]["after"]
                turns = []
                with activate():
                    for index, (text, want) in enumerate(steps):
                        row = client.measure(text, False, snapshot["session"], before)
                        assert index or client.exchange["restart_read"]
                        assert client.exchange["session"] == snapshot["session"]
                        assert not client.exchange["executed"]
                        expect = list(_grade_turn(row, want))
                        context = {
                            "path": name,
                            "text": text,
                            "expected": want,
                            "errors": expect,
                            "calls": row["model_calls"],
                            **client.exchange,
                        }
                        observations.append(context)
                        turns.append(row)
                        print(
                            name,
                            text,
                            context["reply"],
                            context["commits"],
                            expect,
                            flush=True,
                        )
                        before = row["after"]
                save(
                    work / name / "extra.json",
                    dict(
                        snapshot=snapshot,
                        source=proof,
                        appended=turns,
                        http=client.exchanges,
                    ),
                )
    report = {
        "frozen_case": key,
        "permanent_score_change": False,
        "results": observations,
    }
    save(work / "audit.json", report)
    print(
        json.dumps(
            {
                "passed": sum(not t["errors"] for t in observations),
                "n": len(observations),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
