"""Review the additional held-out probes without revising primary scores."""

from collections import Counter
from pathlib import Path

from paths46 import ROOT, read, save
from judge46 import load
from ols46 import UNSUPPORTED


def collect(report, audit, partial=False):
    short = read(ROOT / "concise/results.json")
    assert len(short) == 75 and len({r["paired_id"] for r in short}) == 75
    twins = {x["id"]: x for x in read(ROOT / "independent/results.json")}
    for r in short:
        original = twins[r["paired_id"]]
        assert r["want"] == original["want"] and r["text"] != original["text"]
        z = load(ROOT / r["proof"])
        assert (z["id"], z["text"]) == (r["id"], r["text"])
    metrics = read(ROOT / "concise/counts.json")
    for label in ("sealed", "short"):
        assert metrics[label]["correct"] == sum(
            r[label]["correct"] for r in short if r["group"] != "interference"
        )
    report["concise"] = metrics
    save(audit / "concise.json", short)

    checks = []
    report["catalog_followup"] = {}
    for arm, required in (
        ("choices", 4),
        ("responses", 4),
        ("trialFinal", 4),
        ("dialogue", 10),
        ("dialogue2", 10),
    ):
        path = ROOT / "publication" / arm / "results.json"
        results = read(path) if path.exists() else []
        if not partial:
            assert len(results) == required
        for trial in results:
            first, second = load(ROOT / trial["proof"])["turns"]
            assert first["session"] == second["session"] and first["request"] != second["request"]
            assert first["text"] == trial["first"] and second["text"] == trial["second"]
            assert not first["commits"] and first["before"] == first["after"] == second["before"]
            assert trial["receipt"] == second["commits"] and trial["receipt"] <= 1
            assert not any(x["result"].get("executed") for x in (first, second))
            chosen = second["route"].get("catalog_selection")
            if chosen:
                assert chosen in first["catalog_offer"]["variants"]
                assert chosen["ref"].split("/")[-1] == str(trial["want"].get("asset"))
            if not trial["receipt"]:
                assert second["before"] == second["after"]
            checks.append(
                dict(
                    **trial,
                    arm=arm,
                    restarted=arm in {"responses", "trialFinal"} and trial["id"].endswith("-34"),
                    correct_pair=trial["correct"] and trial["clarified"],
                )
            )
        valid = [r for r in checks if r["arm"] == arm]
        report["catalog_followup"][arm] = dict(
            count=len(valid),
            ok=sum(x["correct_pair"] for x in valid),
            first=sum(x["clarified"] for x in valid),
            errors={x["id"]: x["second_status"] for x in valid if not x["correct_pair"]},
            wrong_change=[x["id"] for x in valid if not x["correct_pair"] and x["receipt"]],
            statuses=dict(Counter(x["second_status"] for x in valid)),
        )
    save(audit / "menu.json", checks)

    samples = []
    stamp = {
        "playground": [1, 1, 1],
        "legacy": [0, 0, 1],
        "choose-again": [0, 0, 0],
        "choose-recover": [0, 0, 1],
        "withdraw": [0, 0, 0, 1],
        "withdraw-recover": [0, 0, 0, 1],
    }
    for label, commits in stamp.items():
        path = Path((ROOT / "logs" / (label + ".log")).read_text().splitlines()[0])
        if not path.is_dir():
            path = ROOT / "playground" / path.name
        assert path.parent == ROOT / "playground"
        rows = read(path / "summary.json")
        assert [x["commits"] for x in rows] == commits
        previous = None
        for record in rows:
            raw = read(path / record["evidence"])
            assert raw["text"] == record["input"] and raw["commits"] == record["commits"]
            assert not raw["result"].get("executed") and (previous is None or raw["before"] == previous)
            if not raw["commits"]:
                assert raw["before"] == raw["after"]
                if label == "legacy":
                    assert record["error"] == UNSUPPORTED
            if label.endswith("-recover") and record["turn"] == 2:
                assert raw["aborted"] and not raw["staged_writes"]
            if label == "choose-recover" and record["turn"] == 3:
                from judge46 import Judge

                expected = next(
                    x
                    for x in read(ROOT / "publication/dialogue2/results.json")
                    if x["check"] == "编号"
                    and x["first"] == rows[0]["input"]
                    and x["second"] in record["input"]
                )
                judge = Judge()
                try:
                    assert judge.compare(raw["before"], raw["after"], expected["want"], raw)["correct"]
                finally:
                    judge.close()
            previous = raw["after"]
            samples.append(
                dict(**record, group=label, proof=str((path / record["evidence"]).relative_to(ROOT)))
            )
    save(audit / "user_walkthrough.json", samples)
    report["walkthrough"] = dict(turns=len(samples), unchanged=sum(not r["commits"] for r in samples))
    report["pending_test"] = {}
    paired = []
    for key in ("control", "purpose", "purpose-repeat-2", "purpose-repeat-3"):
        src = ROOT / "diagnostic/pending" / key / "results.json"
        results = read(src) if src.exists() else []
        if not partial:
            if key in ("control", "purpose"):
                assert len(results) == 15
            else:
                assert sorted(r["id"] for r in results) == sorted(
                    report["pending_test"]["control"]["failed"]
                )
        for row in results:
            a, b = load(ROOT / row["proof"])["turns"]
            assert a["after"] == b["before"] and a["session"] == b["session"]
            assert [a["text"], b["text"]] == row["steps"]
            assert not any(y["result"].get("executed") for y in (a, b))
            paired.append(dict(**row, arm=key))
        report["pending_test"][key] = dict(
            n=len(results),
            ok=sum(x["correct"] for x in results),
            applied=sum(bool(x["extra"]) for x in results),
            failed=[x["id"] for x in results if not x["correct"]],
        )
    save(audit / "pending_test.json", paired)
