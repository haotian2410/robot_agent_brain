"""Cross-check the memory projection against independently received observations."""
import argparse
from collections import Counter
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def reused_only(root, repair, steps, calls):
    """Verify the protected clause, not the entire message.

    New work explicitly appended while the old step was waiting has not
    gone through D, the router or U yet. Verify the inputs of those calls.
    """
    interpret = {"task_decomposition", "decision_router", "task_understanding"}
    if not any(call["stage"] in interpret for call in calls):
        return True
    if not 1 <= repair["step"] < len(steps):
        return False
    def sources(rows):
        return {s.strip() for step in rows for s in
                (step.get("source_instructions") or [step["instruction"]])}
    old = sources(steps[:repair["step"]])
    new = sources(steps[repair["step"]:])
    for call in calls:
        if call["stage"] not in interpret:
            continue
        evidence = read(root / call["evidence"]) if call.get("evidence") else {}
        if not evidence:
            return False
        if call["stage"] == "decision_router":
            inputs = evidence["call"].get("clauses", [])
        else:
            item = json.loads(evidence["request"]["messages"][-1]["content"])
            inputs = [item.get("instruction", "")]
        if not inputs or any(not text or text.strip() in old
                             or not any(x and x in text for x in new) for text in inputs):
            return False
    return True


def check(root, rec, prev, transactions, requests):
    tid = rec.get("task")
    sid = rec.get("session")
    folder = root / rec["folder"]
    if not tid or not sid or not str(tid).isdigit() or Path(str(sid)).name != str(sid):
        return None
    turn_id = "web-"+str(tid)
    entry = root / "runtime/tasks" / str(sid) / "conversation/turns" / (turn_id+".json")
    journal = read(entry)
    raw = read(folder / "task_result.json")
    meta = rec["sync"]
    obj_ids = {o["object_id_in_scene"] for o in read(folder / "scene.json").get("objects", [])}
    turn = journal.get("turn") or {}
    g = journal.get("goals") or {}
    facts = g.get("confirmed") or {}
    changes = g.get("revisions") or []
    last = changes[-1] if changes else {}
    outcome = rec.get("status")
    lifecycle = g.get("lifecycle")
    issues = []
    checks = []
    def require(valid, label):
        (checks if valid else issues).append(label)
    require(entry.is_file(), "has_turn")
    require(turn.get("session_id")==sid and turn.get("turn_id")==turn_id,"session")
    require(last.get("turn")==turn_id and last.get("utterance")==rec["user"],"revision")
    require(turn.get("final_outcome")==outcome,"outcome")
    # Newer web servers report all calls in a turn. Cross-check them with
    # raw per-attempt files instead of trusting a single success counter.
    metrics = raw.get("metrics") or {}
    if "model_stage_counts" in metrics:
        calls = rec.get("calls") or []
        require(metrics["model_stage_counts"] == dict(Counter(c["stage"] for c in calls)),
                "stage_counts_match_raw_calls")
        reported = metrics.get("model_call_details") or []
        require(Counter((c["stage"], c.get("request_id")) for c in reported)
                == Counter((c["stage"], c.get("request")) for c in calls), "scoped_attempts")
        require(metrics.get("model_calls") == len(calls), "attempt_count")
        if repair := metrics.get("semantic_reuse"):
            require(reused_only(root, repair, metrics.get("steps") or [], calls), "no_reinterpretation")
    commits = [e for e in raw.get("commitReceipts") or [] if e.get("status")=="committed"]
    tx = [e.get("transactionID") for e in commits]
    for txn in tx:
        require(txn and transactions.setdefault(txn,tid)==tid, "unique_publication")
    if facts:
        if facts.get("source_turn")==turn_id:
            require(facts.get("transaction_ids")==tx, "receipt_provenance")
        fact_state = [facts.get(k) for k in ("scene_id","version","sub_version","digest")]
        state = [meta["identity"].get(k) for k in ("scene_id","scene_version","scene_sub_version","sceneDigest")]
        require(fact_state == state, "confirmed_identity")
        focus = set(facts.get("focus",[]))
        hand_ids = {v for v in facts.get("hands",{}).values() if v is not None}
        require(focus|hand_ids <= obj_ids, "valid_object_ids")
    elif obj_ids and lifecycle != "needs_verification":
        issues.append("no_confirmed_scene")
    if outcome=="plan_ready":
        require(lifecycle=="planned" and bool(g.get("remaining")), "plan_remains")
        require(not rec.get("control"),"plan_only_no_dispatch")
    if lifecycle in ("cancelled","completed"):
        require(not g.get("remaining") and not g.get("queued_goals"), "nothing_pending")
    if outcome=="answered" and not any(i.get("completed_outcome")=="scene_updated"
                                        for i in turn.get("step_ledger",[])):
        require(not commits,"answer_without_write")
    if facts and facts.get("source_turn")==turn_id and lifecycle!="needs_verification":
        verified_runs = [c["request"] for c in rec["control"]
                         if c.get("acknowledged") and c.get("state_writeback")=="committed"]
        require(facts.get("control_run_ids")==verified_runs,"control_provenance")
    for c in rec["control"]:
        require(requests.setdefault(c["request"],tid)==tid, "unique_dispatch")
    if prev and prev.get("session")==sid and prev.get("turn")==rec["turn"]-1:
        require(prev["sync"]["identity"]==meta.get("before"), "continuous_scene")
        if not rec["control"] and facts and prev.get("facts") and not facts.get("unknown_hands"):
            require(prev["facts"].get("hands")==facts.get("hands"), "held_state_unchanged")
    pending = [s for s in turn.get("step_ledger",[]) if s["status"] in ("not_run","plan_ready_unexecuted")]
    if pending:
        require(lifecycle not in ("completed","cancelled"),"not_completed_early")
    return dict(task=tid, session=sid, row=rec["row"], turn=rec["turn"], lifecycle=lifecycle,
                intent=last.get("intent"),goal_id=g.get("goal_id"), source=str(entry.relative_to(root)),
                passing=checks, issues=issues, summary=outcome, remaining=g.get("remaining"),
                facts=facts, pending=[s["step_id"] for s in pending], user=rec["user"],
                effective=turn.get("effective_instruction"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("suites",nargs="+")
    args = p.parse_args()
    transactions,requests,latest = {},{},{}
    for run in args.suites:
        rows = []
        for rec in read(args.root/"audit"/(run+"_evidence.json")):
            sid = rec["session"]
            got = check(args.root,rec,latest.get(sid),transactions,requests)
            if got:
                rows.append(got)
                latest[sid] = dict(rec,facts=got["facts"])
        (args.root/"audit"/(run+"_memory.json")).write_text(json.dumps(rows,ensure_ascii=False,indent=1))
        print(run,len(rows),"review",sum(bool(r["issues"]) for r in rows),
              Counter(k for r in rows for k in r["issues"]))

if __name__=="__main__":
    main()
