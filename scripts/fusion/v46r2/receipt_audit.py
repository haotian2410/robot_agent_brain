"""Read-only accounting of published worlds and duplicate requests for both engines."""

from collections import Counter
import sys

from locked_r2 import R2, ROOT, checked
from paths46 import read, save
from judge46 import load
from robot_agent_brain.web.protocol import digest as scene_digest


COUNTS = dict(fresh=260, continuation=136, edits=220, ols=14, memory=80, supplement=40)


def inspect(tag, group, partial):
    records = R2 / tag / group / "records"
    totals = Counter()
    ids = set()
    transactions = set()
    issues = []
    protected = []
    for p in sorted(records.glob("*.json")):
        record = load(p)
        version = 0
        prior = None
        for r in record["turns"]:

            def check(condition, name, request=r["id"], path=p):
                if not condition:
                    issues.append(dict(id=request, record=str(path.relative_to(ROOT)), reason=name))

            totals["turns"] += 1
            check(prior is None or prior == r["before"], "continuity")
            prior = r["after"]
            check(r["fresh"] and r["dup_ok"] and r["retry_checked"], "idempotency")
            check(r["request"] not in ids, "same_request")
            ids.add(r["request"])
            totals["duplicate_checks"] += int(r["dup_ok"])
            check(r["session"] == record["session"], "session_scope")
            check(r["commits"] in (0, 1), "duplicate_publish")
            check(not r["result"].get("executed"), "control")
            totals["executed"] += int(bool(r["result"].get("executed")))
            tr = r["route"]
            lane = tr.get("lane")
            totals[lane] += 1
            if lane in ("edit", "robot"):
                check(not r["model_calls"] and tr["gate"]["embedding_calls"] == 1, "fast_inference")
                check(r["commits"] == int(lane == "edit"), "wrong_publish")
                if lane == "edit":
                    check(len(tr["plan"]["operations"]) == 1, "edit_size")
            totals["commits"] += r["commits"]
            version += r["commits"]
            check(version == r["published_revision"], "revision")
            rec = r["result"].get("commitReceipts") or []
            if r["commits"]:
                check(bool(rec), "no_receipt")
                if rec:
                    last = rec[-1]
                    check(last["sceneDigest"] == scene_digest(prior), "receipt_hash")
                    check(
                        all(last[k] == prior[k] for k in ("scene_id", "scene_version")),
                        "receipt_version",
                    )
                    check(all(v["status"] == "committed" for v in rec), "incomplete_commit")
                    for step in rec:
                        check(step["transactionID"] not in transactions, "reused_transaction")
                        transactions.add(step["transactionID"])
            else:
                check(r["before"] == prior, "partial_change")
                check(not rec, "receipt_without_publication")
            if r.get("aborted") and r.get("staged_writes"):
                protected.append(r["id"])
                check(not r["commits"] and r["before"] == r["after"], "rollback")
        ref = read(ROOT / record["public"])
        check(prior == ref["scene"] and version == ref["revision"], "public_world")
    if not partial:
        assert totals["turns"] == COUNTS[group], (tag, group, totals)
    return dict(counts=dict(totals), issues=issues, protected=protected)


def main(partial=False):
    checked()
    rows = {}
    for tag in ["old", "new"]:
        totals = Counter()
        rows[tag] = {}
        for group in COUNTS:
            values = inspect(tag, group, partial)
            totals.update(values["counts"])
            if values["issues"]:
                print(tag, group, len(values["issues"]), values["issues"][:3])
            rows[tag][group] = values
        rows[tag]["total"] = dict(totals)
        print(tag, dict(totals))
    save(R2 / "audit" / ("receipts-partial.json" if partial else "receipts.json"), rows)


if __name__ == "__main__":
    main("--partial" in sys.argv)
