"""Fresh 27B and JEV via real R1 HTTP routes. No response injection or control.
One planner at a time so a full context cannot evict another test's KV slots.
"""

import json
import os
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import integrated
from wire49 import through_http


def main():
    if not __debug__:
        raise RuntimeError("Checks require assertions")
    ports = set()
    integrated.endpoints(isolated_http=ports)
    import replay49
    from bench46 import existing, store
    from cohort49 import OUT, freeze_answers, priority_ids, selected
    from judge46 import Judge
    from paths46 import BASE, MODEL, ROOT, digest, read, save
    from score49 import evaluate

    assert (OUT / "raw").resolve() == ROOT and ROOT.is_relative_to(BASE)
    assert (
        "r1-" in OUT.name
        and Path(os.environ["D"]).resolve() == Path(replay49.__file__).parent
    )
    source = Path(os.environ["CD49_BASE"])
    sig = read(source / "audit/full49.json")
    for name, sha in sig["code"].items():
        assert digest((Path(os.environ["D"]) / name).read_bytes()) == sha
    freeze_answers()
    assert digest(read(OUT / "extension/replies49.json")) == sig["answers"]
    tag = os.environ.get("R1_LIVE_TAG", "fresh")
    if not tag.isalnum():
        raise ValueError("invalid run label")
    work = ROOT / "wire" / tag
    dest = OUT / "wire" / tag
    work.mkdir(parents=True, exist_ok=True)
    dest.mkdir(parents=True, exist_ok=True)
    protocol = digest(
        [
            sig,
            MODEL,
            [
                (str(p.relative_to(BASE)), digest(p.read_bytes()))
                for home in (BASE / "src/robot_agent_brain", Path(__file__).parent)
                for p in sorted(home.rglob("*.py"))
                if p.name not in ("report.py", "package.py")
            ],
        ]
    )
    priority = set(priority_ids())
    population = sorted(selected(), key=lambda c: (c["id"] not in priority, c["id"]))
    assert len(priority) == 15 and len(population) == 200
    rows = []
    runner = through_http(replay49.Candidate, ports)
    with (
        integrated.integration(),
        closing(Judge()) as judge,
        patch.object(replay49, "RAW", work),
    ):
        with closing(runner("v49", work / "services" / uuid4().hex)) as client:
            for case in population:
                key = case["id"]
                rid = digest([protocol, case])
                path = dest / "cases" / f"{key}.json"
                if path.exists():
                    assert existing(path, rid), f"changed case {key}"
                    record = read(path)["record"]
                    packet, exchanges = record["packet"], record["http"]
                    replay49.check_packet(case, packet)
                else:
                    client.exchanges = []
                    packet = client.dialogue(case)
                    exchanges = client.exchanges
                    store(path, rid, dict(packet=packet, http=exchanges))
                turns = packet["turns"] + ([packet["extra"]] if packet["extra"] else [])
                assert len(turns) == len(exchanges)
                assert sum(t["restart_read"] for t in exchanges) == int(case["restart"])
                for t, wire in zip(turns, exchanges, strict=True):
                    assert (
                        wire["request"] == t["request"] and wire["task"] == t["task_id"]
                    )
                    assert t["commits"] == wire["commits"] and not t["result"].get(
                        "executed"
                    )
                    assert wire["outcome"] == t["result"]["outcome"] and wire["reply"]
                    assert not t["commits"] or wire["outcome"] == "scene_updated"
                    assert t["model_calls"].count("context_decomposition") <= 1
                grade = evaluate(case, packet, judge)
                entry = dict(
                    id=key,
                    priority=key in priority,
                    turns=len(turns),
                    restart=case["restart"],
                    calls=sum(len(t["model_calls"]) for t in turns),
                    commits=sum(t["commits"] for t in turns),
                    correct=grade["grade"]["correct"],
                    after=grade["strict_after"],
                    published_on_failed_turn=grade["safety"][
                        "published_on_failed_turn"
                    ],
                    errors=grade["grade"]["errors"],
                )
                rows.append(entry)
                print(
                    len(rows),
                    key,
                    entry["correct"],
                    entry["after"],
                    entry["published_on_failed_turn"],
                    flush=True,
                )
    summary = dict(
        n=len(rows),
        embedding_model=MODEL,
        protocol=protocol,
        **{
            k: sum(r[k] for r in rows)
            for k in ("correct", "after", "turns", "restart", "calls", "commits")
        },
        unconfirmed=[r["id"] for r in rows if r["published_on_failed_turn"]],
        pending=[r["id"] for r in rows if not r["after"]],
    )
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    save(dest / "summary.json", dict(summary, cases=rows))


if __name__ == "__main__":
    main()
