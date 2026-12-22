"""Offline V2/V3 reporting must not turn missing evidence into free or correct work."""

import hashlib
import json
import runpy
from pathlib import Path

import pytest

TOOL = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/fusion/compare_v3.py"))
CD = "context_decomposition"
JEV = "decision_router"


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def suite(root, tag, *, first="edit, count", version=1, offset=0):
    """Two tasks, one dependency skip, and one session that never started."""
    batch = root / tag / "batch-one"
    case = batch / "sessions" / "C"
    session = f"{tag}-session"
    instructions = [first, "left", "again"]
    save(
        batch / "input.json",
        {
            "sessions": [
                {
                    "name": "C",
                    "instructions": instructions,
                    "turn_expectations": [{"routes": ["scene_edit", "scene_query"]}, {"routes": ["robot_task"]}, {}],
                },
                {"name": "D", "instructions": ["missing"]},
            ]
        },
    )
    save(batch / "summary.json", {"turns": [{"session": "D", "turn": 0, "status": "failed"}]})
    save(case / "session.json", {"name": "C", "sessionID": session})
    save(case / "original_scene.json", {"scene_id": 7, "scene_version": version, "objects": []})
    save(case / "turns/0003/task_result.json", {"status": "skipped"})
    audit = []
    for n, text in enumerate(instructions[:2], 1):
        folder = case / "turns" / f"{n:04d}"
        task = n + offset
        calls = []
        steps = [
            {"source_span": [0, 4], "source_text": first[:4]},
            {"source_span": [6, len(first)], "source_text": first[6:]},
        ]
        stages = [CD, CD, JEV, "task_understanding"] if n == 1 else [CD]
        for i, stage in enumerate(stages):
            rid = f"{tag}-{task}-{i}"
            raw = {
                "stage": stage,
                "request_id": rid,
                "elapsed_seconds": 1,
                "status": "succeeded",
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            }
            if stage == JEV:
                raw.update(
                    clauses=["edit", "count"],
                    routes=["scene_edit", "scene_query"],
                    guard_status="passed",
                    usage={"prompt_tokens": 3, "completion_tokens": 0},
                )
            if i == 0 and n == 1:
                raw.update(status="failed", error_code="bad_ref")
            if i == 1:
                raw["retry_index"] = 1
            if stage == "task_understanding":
                raw.update(understanding_domain="scene_edit", usage={"prompt_tokens": 11})
            path = root / "diagnostics" / stage / f"{rid}.json"
            save(
                path,
                {
                    "task_id": task,
                    "call": raw,
                    "response": '{"intent":"new_task"}',
                    "request": {"messages": [{"content": json.dumps({"current_input": text})}]},
                },
            )
            calls.append({"stage": stage, "request": rid, "evidence": str(path.relative_to(root))})
        metrics = {
            "model_calls": len(calls),
            "model_stage_counts": {s: stages.count(s) for s in stages},
            "model_call_details": [{"stage": c["stage"], "request_id": c["request"]} for c in calls],
            "task_timing": {"agent_through_release_s": n * 5},
        }
        outcome = "answered" if n == 1 else "clarification_required"
        code = None if n == 1 else "scene_reference_unresolved"
        if n == 1:
            metrics.update(
                decomposition_pages=[
                    {"covered_from": 0},
                    {
                        "covered_from": 0,
                        "covered_to": len(text),
                        "steps": steps,
                        "call": {"request_id": calls[1]["request"]},
                    },
                ],
                context_decomposition={"decision": {"intent": "new_task", "steps": steps}, "steps": steps},
            )
        else:
            metrics.update(
                semantic_reuse={"field": "selection"},
                context_decomposition={
                    "decision": {"intent": "continue", "steps": []},
                    "steps": [{"origin": "pending"}],
                    "segments": [{"prepared": [True]}],
                },
            )
        save(
            folder / "task_result.json",
            {"taskID": task, "sessionID": session, "metrics": metrics, "outcome": outcome, "error": {"code": code}},
        )
        (folder / "screenshot.png").write_bytes(b"frame")
        audit.append(
            {
                "suite": tag,
                "task": task,
                "session": session,
                "row": "C",
                "turn": n,
                "folder": str(folder.relative_to(root)),
                "user": text,
                "status": outcome,
                "code": code,
                "calls": list(reversed(calls)),
                "actual_routes": [],
                "sync": {"ok": True, "image_sha256": hashlib.sha256(b"frame").hexdigest()},
            }
        )
    save(root / "audit" / f"{tag}_evidence.json", audit)
    return batch


def test_public_order_retries_and_missing_usage(tmp_path):
    batch = suite(tmp_path, "trial")
    (batch / "sessions/C/turns/0002/screenshot.png").write_bytes(b"different")
    save(tmp_path / "audit/trial_checks.json", [{"task": 1, "row": "C", "turn": 1, "ok": True}])
    save(
        tmp_path / "audit/trial_dimensions.json",
        [
            {
                "task": 1,
                "session": "trial-session",
                "row": "C",
                "turn": 1,
                "source": "audit-A",
                "binding": False,
                "split": True,
            }
        ],
    )
    output = tmp_path / "report"
    stats = TOOL["compare"](tmp_path, output, v3=["trial"])["totals"]["v3"]
    assert stats["scheduled"] == 4 and stats["submitted"] == 2
    assert stats["unsubmitted"] == {"session_setup_failed": 1, "skipped": 1}
    calls = [json.loads(line) for line in (output / "attempts.jsonl").read_text().splitlines()]
    assert [x["stage"] for x in calls] == [CD, CD, JEV, "task_understanding", CD]
    assert stats["attempts"]["qwen"]["attempts"] == 4
    assert stats["attempts"]["jev"]["attempts"] == 1
    assert stats["stages"][CD]["retries"] == 1
    assert stats["stages"][CD]["errors"] == {"bad_ref": 1}
    assert stats["stages"][CD]["rejected_intents"] == {"new_task": 1}
    assert stats["stages"]["task_understanding.scene_edit"]["attempts"] == 1
    assert stats["per_turn"]["elapsed"]["median"] == 7.5
    assert stats["per_turn"]["elapsed"]["p95"] == 10
    assert stats["per_turn"]["all"]["calls"]["mean"] == 2.5
    assert stats["per_turn"]["all"]["seconds"]["median"] == 2.5
    assert stats["per_turn"]["all"]["prompt_tokens"]["total"] == 44
    assert stats["per_turn"]["all"]["completion_tokens"]["missing"] == 1
    assert stats["per_turn"]["jev"]["completion_tokens"]["total"] == 0
    assert stats["synchronized"]["passed"] == 1 and stats["synchronized"]["total"] == 2
    assert stats["sync_errors"] == {"screenshot_file_changed": 1}
    assert stats["historical"]["scene_reference_unresolved"]["percent"] == 50
    assert stats["context"]["offsets_and_tail"]["passed"] == 1
    assert stats["context"]["prepared_steps"] == stats["context"]["reuse_without_jev_u"] == 1
    assert stats["context"]["multi_step"] == 1
    assert stats["context"]["cd_intent"] == {"new_task": 1, "continue": 1}
    assert stats["accuracy"]["split"]["percent"] == 100
    assert stats["accuracy"]["jev"]["percent"] == 100 and stats["accuracy"]["jev"]["total"] == 1
    assert stats["routing"]["coverage"] == {"prepared_or_reused": 1, "same_cardinality": 1}
    assert stats["accuracy"]["binding"]["percent"] == 0
    assert stats["accuracy"]["context"]["percent"] is None
    assert stats["accuracy"]["skill"]["total"] == 0


def test_missing_and_partial_audits_are_not_zero_measurements(tmp_path):
    batch = suite(tmp_path, "a")
    (tmp_path / "audit/a_evidence.json").unlink()
    path = batch / "sessions/C/turns/0001/task_result.json"
    result = read(path)
    # Legacy public counts described only the last child of a composite task.
    m = result["metrics"]
    del m["model_stage_counts"]
    m.update(model_calls=1, model_call_details=m["model_call_details"][-1:])
    save(path, result)
    path = batch / "sessions/C/turns/0002/task_result.json"
    result = read(path)
    result["metrics"].update(model_calls=2, model_stage_counts={CD: 2})
    save(path, result)
    rows = TOOL["load_suite"](tmp_path, "a")
    assert rows[0]["cost"]["all"]["calls"] == 4
    assert rows[1]["cost"]["all"]["calls"] is None
    stats = TOOL["summarize"](rows)
    assert stats["attempts"]["all"]["attempts"] == 5
    assert stats["per_turn"]["all"]["calls"]["n"] == 1
    assert stats["synchronized"]["total"] == 0


def test_alignment_respects_history_and_keeps_repeated_comparisons_separate(tmp_path):
    suite(tmp_path / "baseline", "old")
    suite(tmp_path, "new", version=10)
    suite(tmp_path, "again", offset=20)
    suite(tmp_path, "changed", first="move, count", offset=30)
    result = TOOL["compare"](tmp_path, tmp_path / "out", pairs=[("old", "new"), ("old", "again"), ("old", "changed")])
    assert result["totals"]["v2"]["submitted"] == 2
    assert result["totals"]["v3"]["submitted"] == 6
    assert result["paired"]["matched"] == 4
    assert result["paired"]["v2"]["submitted"] == 4
    assert result["paired"]["delta_v3_minus_v2"]["qwen"]["calls"]["mean"] == 0
    different = result["pairs"]["old → changed"]["alignment"]
    assert different["different_user"] == 1 and different["different_history"] == 2
    assert result["pairs"]["old → new"]["alignment"] == {"aligned": 2, "neither_submitted": 2}


def test_stale_or_duplicate_evidence_is_rejected(tmp_path):
    suite(tmp_path, "a")
    p = tmp_path / "diagnostics" / CD / "a-1-0.json"
    original = read(p)
    save(p, {**original, "task_id": 42})
    with pytest.raises(ValueError, match="Mismatched diagnostic"):
        TOOL["load_suite"](tmp_path, "a")
    save(p, original)
    p = tmp_path / "audit/a_dimensions.json"
    save(p, [{"task": 1, "session": "stale", "row": "C", "turn": 1, "source": "x", "skill": True}])
    with pytest.raises(ValueError, match="Stale grade"):
        TOOL["load_suite"](tmp_path, "a")
    save(p, [])
    p = tmp_path / "audit/a_evidence.json"
    rows = read(p)
    save(p, [*rows, rows[0]])
    with pytest.raises(ValueError, match="Duplicate audit turn"):
        TOOL["load_suite"](tmp_path, "a")


def test_no_route_credit_for_unaligned_labels_or_blocked_motion(tmp_path):
    suite(tmp_path, "r")
    path = tmp_path / "diagnostics" / JEV / "r-1-2.json"
    logged = read(path)
    logged["call"].update(routes=["robot_task", "scene_query"], guard_status="blocked")
    save(path, logged)
    stats = TOOL["summarize"](TOOL["load_suite"](tmp_path, "r"))
    assert stats["accuracy"]["jev"]["total"] == 1 and stats["accuracy"]["jev"]["passed"] == 0
    assert stats["routing"]["correct_clauses"] == 1
    risk = stats["routing"]["edit_or_query_without_robot"]
    assert risk["raw_robot_route"] == 1
    assert risk["routed_to_robot_u"] == risk["skill_requests"] == risk["dispatch_receipts"] == 0
    logged["call"].update(clauses=["merged"], routes=["scene_edit"])
    save(path, logged)
    stats = TOOL["summarize"](TOOL["load_suite"](tmp_path, "r"))
    assert stats["accuracy"]["jev"]["total"] == 0
    assert stats["routing"]["coverage"]["clause_count_differs"] == 1


def test_initial_fixture_and_inference_inputs_must_match(tmp_path):
    suite(tmp_path / "baseline", "a")
    folder = suite(tmp_path, "b") / "sessions/C"
    old = TOOL["load_suite"](tmp_path / "baseline", "a")
    save(folder / "original_scene.json", {"scene_id": 7, "objects": [1]})
    new = TOOL["load_suite"](tmp_path, "b")
    assert TOOL["align_reason"](old[0], new[0]) == "different_initial"
    save(folder / "turns/0001/start_task.json", {"command": "other instruction"})
    with pytest.raises(ValueError, match="Instruction mismatch"):
        TOOL["load_suite"](tmp_path, "b")


def test_prelease_identity_missing_and_conflicting_are_distinct(tmp_path):
    batch = suite(tmp_path, "test")
    path = tmp_path / "audit/test_evidence.json"
    audit = read(path)
    for row in audit:
        row["sync"].update(ok=False, issues=["result_identity"], identity={"scene_id": 9})
    save(path, audit)
    result = batch / "sessions/C/turns/0002/task_result.json"
    save(result, {**read(result), "scene_id": 10})
    stats = TOOL["summarize"](TOOL["load_suite"](tmp_path, "test"))
    assert stats["synchronized"]["passed"] == 0
    assert stats["sync_errors"] == {"result_identity": 2}
    assert stats["result_identity_missing"] == stats["result_identity_conflicts"] == 1
