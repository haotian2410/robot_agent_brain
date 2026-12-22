"""Independent browser V3.1 grading tests. No historical campaign or network access."""

import json
from copy import deepcopy
from importlib import import_module
from pathlib import Path

import pytest
from PIL import Image


@pytest.fixture
def tool(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    return import_module("scripts.fusion.browser_v31")


def save(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data), encoding="utf8")


def command(idx, kind, target=None):
    return {
        "skill_name": kind,
        "arm": "single",
        "parameters": {"target": target} if target else {},
        "command_id": str(idx),
    }


def transfer(src, dst, distance=0, relation="at"):
    return {"skill": "transfer", "source": src, "destination": dst, "relation": relation, "distance_m": distance}


def test_command_chain_and_helper_targets(tool):
    commands = [
        command(i, k, t)
        for i, (k, t) in enumerate(
            [
                ("approach", 7),
                ("pick", 7),
                ("lift_up", None),
                ("retreat", 7),
                ("approach", 9),
                ("put", 9),
                ("retreat", 9),
            ],
            1,
        )
    ]
    actions, errors = tool.normalize_commands(commands)
    assert not errors and actions[0]["commands"] == list("1234567")
    expected = {"actions": [transfer(7, 9)]}
    assert tool.verdict(tool.action_checks(expected, actions).values())
    commands[4]["parameters"]["target"] = 10
    assert tool.normalize_commands(commands)[1]
    commands[0]["depends_on"] = ["6"]
    assert "invalid_command_identity_or_dependency" in tool.normalize_commands(commands)[1]


def test_required_order_distance_and_extras(tool):
    a, b, c = transfer(7, 11, 0.08, "left"), transfer(8, 11, 0.12, "right"), transfer(9, 12)
    exp = {"actions": [a, b, c]}
    reversed_order = tool.action_checks(exp, [b, a, c])
    assert reversed_order["bindings"] and not reversed_order["action_order"]
    exp["interchangeable_prefix"] = 2
    assert tool.verdict(tool.action_checks(exp, [b, a, c]).values())
    assert not tool.action_checks(exp, [a, c, b])["action_order"]
    assert not tool.action_checks(exp, [dict(a, distance_m=None), b, c])["distance_1"]
    assert not tool.action_checks(exp, [dict(a, relation="right"), b, c])["relation_1"]
    assert not tool.action_checks(exp, [a, b, c, c])["bindings"]


def scene(version=1, ids=(7,)):
    return {
        "scene_id": 2,
        "scene_version": version,
        "objects": [
            {
                "object_id_in_scene": i,
                "components": [{"component_type": "Semantic", "properties": {"semantic_name": "apple"}}],
            }
            for i in ids
        ],
    }


def identity(tool, sc):
    return {
        "scene_id": 2,
        "scene_version": sc["scene_version"],
        "scene_sub_version": 0,
        "sceneDigest": tool.evidence.digest(sc),
    }


def test_created_ids_and_exact_edit_scope(tool):
    a, b = scene(), scene(2, (7, 8))
    ok, created = tool.check_effect({"add": {"kind": "apple", "count": 1}}, a, b, [])
    assert ok and created == [8]
    c = deepcopy(b)
    mesh = {"component_type": "MeshRenderer", "properties": {"forceOverrideColor": "#0000FF"}}
    c["objects"][1]["components"].append(mesh)
    exp = {"color": {"ids": ["$created"], "value": "#0000FF"}}
    assert tool.check_effect(exp, b, c, created)[0]
    c["objects"][0]["components"].append(mesh)
    assert not tool.check_effect(exp, b, c, created)[0]
    assert not tool.check_effect({"delete": ["$created"]}, b, scene(3, (8,)), created)[0]


def test_receipts_validate_intermediate_scene_even_if_final_is_unchanged(tool, tmp_path):
    first, middle, last = scene(), scene(2, (7, 8)), scene(3)
    receipts = []
    for a, b, tid in [(first, middle, "t1"), (middle, last, "t2")]:
        rec = dict(identity(tool, b), transactionID=tid, browserID="br", status="committed")
        receipts.append(rec)
        req = {"transactionID": tid, "browserID": "br", "expected": identity(tool, a), "scene": b}
        save(tmp_path / f"gateway_transactions/{tid}.json", {"status": "committed", "request": req, "receipt": rec})
    result = {"scene_commit_status": "committed", "commitReceipts": receipts}
    exp = {"effects": [{"add": {"kind": "apple", "count": 1}}, {"delete": ["$created"]}]}

    def grade():
        return tool.check_transactions(
            tmp_path, result, exp, first, identity(tool, first), last, identity(tool, last), [], "br"
        )[0]

    assert tool.verdict(grade().values())
    path = tmp_path / "gateway_transactions/t1.json"
    data = tool.read(path)
    data["request"]["scene"]["objects"][1]["object_id_in_scene"] = 9
    save(path, data)
    assert not grade()["tx1_record"] and not grade()["tx2_effect"]
    path.unlink()
    assert tool.verdict(grade().values()) is None


def test_control_must_be_absent_even_with_unexecuted_result(tool, tmp_path):
    result = {"request_id": "r", "executed": False, "reply": "The plan is ready."}
    session = {"control": "unavailable"}
    tests, dispatch = tool.check_motion(tmp_path, session, result, {}, {})
    assert not dispatch and tool.verdict(tests.values())
    (tmp_path / "runtime/dispatch/r").mkdir(parents=True)
    tests, dispatch = tool.check_motion(tmp_path, session, result, {}, {})
    assert dispatch == ["r"] and not tests["no_dispatch"]
    result["reply"] = "The robot picked up the bottle."
    assert not tool.check_motion(tmp_path, session, result, {}, {})[0]["no_motion_claim"]


def test_status_and_cancellation_need_positive_evidence(tool, tmp_path):
    exp = {"outcome": "answered", "answer": "status"}

    def grade(result):
        return tool.verdict(tool.check_answer(tmp_path, result, exp, [], "g").values())

    assert grade({"reply": "A plan was generated. No robot motion was executed."})
    assert grade({"reply": "机械臂尚未执行，计划已就绪。"})
    assert not grade({"reply": "The plan was executed."})
    exp["answer"] = "cancel"
    result = {
        "reply": "已取消",
        "conversation": {"goal_id": "g", "lifecycle": "cancelled", "continuation_available": False},
    }
    assert grade(result)
    result["conversation"]["goal_id"] = "other"
    assert not grade(result)


def test_genuine_clarification_vs_technical_failure(tool, tmp_path):
    exp = {"outcome": "clarification_required", "candidates": [9, 10]}

    def grade(reply, code):
        return tool.verdict(
            tool.check_answer(tmp_path, {"reply": reply, "error": {"code": code}}, exp, [], None).values()
        )

    assert grade("Candidate IDs: 10, 9.", "grounding_ambiguous")
    assert not grade("候选 #9、#11", "grounding_ambiguous")
    assert grade("Which one?", "grounding_ambiguous") is None
    assert not grade("Please specify the complete task.", "context_change_evidence_missing")
    assert not grade("Candidate IDs: 9, 10.", "model_timeout")


def test_v31_per_step_role_and_command_ownership(tool):
    roles = {"source": {"ids": [7], "owner": "s"}, "destination": {"ids": [12], "owner": "s"}}
    cd = {
        "protocol": tool.PROTOCOL,
        "decision": {"intent": "update", "steps": [{"id": "p1"}], "removed": [{"id": "p2", "quote": "skip"}]},
        "steps": [{"step_uid": "u", "step_revision": 2, "instruction": "transfer", "origin": "pending"}],
        "segments": [{"step_uids": ["u"], "route": "robot_task"}],
        "records": [
            {
                "step_uid": "u",
                "step_revision": 2,
                "operation_ids": ["op1"],
                "command_ids": ["1"],
                "roles": roles,
                "proposed": True,
            }
        ],
    }
    d = {"outcome": "plan_ready", "metrics": {"command_operation_map": [{"command_id": "1", "operation_id": "op1"}]}}
    calls = [
        {"stage": tool.CD, "diagnostic": "d.json", "pending_aliases": ["p1", "p2"]},
        {"stage": "skill_planning", "retry_index": 0},
    ]
    actions = [dict(transfer(7, 12), commands=["1"])]

    def checks():
        return tool.protocol_checks(cd, d, actions, calls, "skip", "s", {"u": 1})

    assert tool.verdict(checks().values())
    roles["source"]["ids"] = [8]
    assert not checks()["role_coverage"]
    roles["source"]["owner"] = "other"
    assert not checks()["role_owner"]
    cd["decision"]["removed"] = []
    assert not checks()["pending_conservation"]
    cd["records"][0]["command_ids"] = []
    assert not checks()["command_coverage"]


def test_protocol_aliases_and_provenance(tool):
    proposal = {
        "intent": "new_task",
        "steps": [{"id": "n1", "instruction": "grab", "quote": "take", "refs": {"target": "r2"}}],
    }
    checks = tool.check_manifest(proposal, [], "grab")
    assert not checks["no_historical_grant"] and not checks["quoted_user_text"]
    assert not tool.check_manifest({"intent": "status"}, [{"stage": "task_understanding"}], "done?")["no_control_work"]
    assert tool.valid_origin(
        {"origin": "current", "instruction": "grab", "source_text": "grab", "source_span": [0, 4]}, "grab"
    )
    assert not tool.valid_origin(
        {"origin": "current", "instruction": "grab", "source_text": "other", "source_span": [0, 4]}, "grab"
    )


def test_sealed_files_reject_changes(tool, tmp_path):
    path = tmp_path / "label.json"
    save(path, {"target": 8})
    expected = tool.sha(path)
    assert tool.sealed(path, expected)["target"] == 8
    save(path, {"target": 9})
    with pytest.raises(ValueError, match="Changed frozen file"):
        tool.sealed(path, expected)


def recorded(root, tool, monkeypatch):
    """One failed submitted turn, one dependency skip, and one absent case."""
    fixture = scene()
    ident = identity(tool, fixture)
    matrix = {
        "sessions": [
            {"name": "A", "test_id": "A", "scene": "scene.json", "instructions": ["pick", "again"]},
            {"name": "B", "test_id": "B", "scene": "scene.json", "instructions": ["pick"]},
        ]
    }
    label = {"outcome": "plan_ready", "actions": [{"skill": "pick", "target": 7}]}
    labels = {k: {"group": k, "attempt": 1, "turns": [label] * n} for k, n in [("A", 2), ("B", 1)]}
    monkeypatch.setattr(tool, "read_design", lambda root, suite: (matrix, labels, {"A": fixture, "B": fixture}))
    batch = root / "tag/batch-test"
    save(batch / "input.json", matrix)
    health = {
        "capabilities": {"control": "unavailable"},
        "ols_catalog_revision": "cat",
        "decision_router": {"model": "jev", "readout_sha256": "hash"},
    }
    save(
        batch / "summary.json",
        {
            "health": {"agent": health},
            "turns": [
                {"session": "A", "turn": 1, "status": "passed", "taskID": 1},
                {"session": "A", "turn": 2, "status": "skipped"},
            ],
        },
    )
    case = batch / "sessions/A"
    save(case / "session.json", {"name": "A", "sessionID": "s"})
    save(case / "original_scene.json", fixture)
    save(case / "turns/0002/task_result.json", {"status": "skipped", "reason": "session dependency failed"})
    path = case / "turns/0001"
    save(path / "before_scene.json", fixture)
    save(path / "before_scene_identity.json", ident)
    save(path / "scene.json", fixture)
    save(path / "scene_identity.json", ident)
    save(path / "start_task.json", dict(ident, scene=fixture, command="pick", sessionID="s", clientRequestID="key"))
    save(path / "task_request.json", {"instruction": "pick", "taskID": 1, "clientRequestID": "key"})
    save(path / "task_state.json", {"terminal": True, "taskID": 1})
    save(path / "screenshot_metadata.json", dict(ident, width=2, height=1, status="captured"))
    image = Image.new("RGB", (2, 1))
    image.putpixel((1, 0), (100, 0, 0))
    image.save(path / "screenshot.png")
    details = [
        {"stage": tool.CD, "request_id": f"r{i}", "model": "m", "status": s, "retry_index": i}
        for i, s in enumerate(["failed", "succeeded"])
    ]
    result = dict(
        ident,
        sessionID="s",
        taskID=1,
        outcome="clarification_required",
        reply="Which one?",
        executed=False,
        commitReceipts=[],
        metrics={"model_call_details": details, "model_stage_counts": {tool.CD: 2}},
    )
    save(path / "task_result.json", result)
    return path


def test_planned_denominator_retries_and_independent_verdict(tool, tmp_path, monkeypatch):
    recorded(tmp_path, tool, monkeypatch)
    rows = tool.audit_run(tmp_path, "test", tmp_path, "gate", "tag", True)
    assert [r["status"] for r in rows] == ["fail", "upstream_blocked", "not_run"]
    assert rows[1]["after_failure"] == 1
    summary = tool.summarize(rows)
    assert summary["planned"] == 3 and summary["submitted"] == 1
    assert summary["complete_pass"] == 0 and summary["runner_pass_external_fail"] == 1
    assert summary["timing_and_tokens"]["stages"][tool.CD]["retries"] == 1
    assert summary["protocol"]["missing"] == 1


def test_result_only_grade_does_not_require_candidate_protocol(tool, tmp_path, monkeypatch):
    path = recorded(tmp_path, tool, monkeypatch)
    result = tool.read(path / "task_result.json")
    result.update(
        outcome="plan_ready",
        reply="The plan is ready. No robot motion was executed.",
        request_id="p",
        plan={
            "scene_id": 2,
            "scene_version": 1,
            "scene_digest": result["sceneDigest"],
            "request_id": "p",
            "commands": [command(1, "PickUp", 7)],
        },
    )
    save(path / "task_result.json", result)
    rows = tool.audit_run(tmp_path, "test", tmp_path, "gate", "tag", True)
    assert rows[0]["status"] == "pass" and rows[0]["protocol_ok"] is None
    assert tool.compare_row(rows[0], rows[0])["same_history_only"] == "retained"
    changed = dict(rows[0], prior_effects="prior mismatch")
    assert tool.compare_row(rows[0], changed)["same_history_only"] is None
    assert tool.compare_row(rows[0], dict(rows[0], catalog="other"))["transition"] == "setup_changed"
    save(tmp_path / "runtime/tasks/s/gateway_transactions/orphan.json", {"status": "committed"})
    rows = tool.audit_run(tmp_path, "test", tmp_path, "gate", "tag")
    assert rows[0]["status"] == "insufficient" and rows[0]["unassigned_session_transactions"] == ["orphan"]


def test_replays_cannot_replace_first_evidence(tool, tmp_path, monkeypatch):
    recorded(tmp_path, tool, monkeypatch)
    run = ("attempt", tmp_path, "gate", "tag")
    with pytest.raises(ValueError, match="new version"):
        tool.run(tmp_path, tmp_path / "out", [run, run])
    tool.run(tmp_path, tmp_path / "out", [run])
    with pytest.raises(FileExistsError):
        tool.run(tmp_path, tmp_path / "out", [run])


def test_focus_first_attempt_is_never_replaced_by_later_success(tool, tmp_path, monkeypatch):
    recorded(tmp_path, tool, monkeypatch)
    original = tool.audit_run(tmp_path, "test", tmp_path, "gate", "tag")[0]
    rows = [
        dict(original, suite="focus", case=f"F-{n}", attempt=n, session=f"s{n}", status="fail" if n == 1 else "pass")
        for n in (1, 2, 3)
    ]
    info = tool.summarize(rows)
    assert info["first"]["pass"] == 0 and info["reruns"]["pass"] == 2
    assert info["first"]["planned"] == 1 and info["reruns"]["planned"] == 2
    assert not info["stability"]["A"]["all_three_pass"]
    assert info["timing_and_tokens"]["passed_after_model_retry"] == 2


def test_environment_failure_cannot_hide_dispatch(tool):
    assert tool.status_of({"expected_outcome": False}, "failed", "model_unavailable") == "environment"
    assert tool.status_of({"no_dispatch": False}, "failed", "model_unavailable") == "fail"
    assert tool.status_of({"synchronized": None}, "plan_ready", None) == "insufficient"


def test_changed_manifest_and_stale_audit_are_rejected(tool, tmp_path, monkeypatch):
    path = recorded(tmp_path, tool, monkeypatch)
    audit = tmp_path / "audit/tag_evidence.json"
    save(audit, [{"suite": "tag", "row": "A", "turn": 1, "task": 99}])
    with pytest.raises(ValueError, match="Conflicting task IDs"):
        tool.audit_run(tmp_path, "test", tmp_path, "gate", "tag")
    audit.unlink()
    manifest = path.parents[3] / "input.json"
    foreign = tool.read(manifest)
    foreign["sessions"][0]["instructions"][0] = "other"
    save(manifest, foreign)
    with pytest.raises(ValueError, match="pre-registered"):
        tool.audit_run(tmp_path, "test", tmp_path, "gate", "tag")


def test_unseen_actor_state_is_not_reused_for_secondary_protocol(tool, tmp_path):
    path = tmp_path / "diagnostics/u.json"
    save(path, {"request": {"messages": [{"content": '{"instruction":"grab", "scene":{}}'}]}})
    call = {"stage": "task_understanding", "diagnostic": "diagnostics/u.json", "domain": "robot_task"}
    tool.inspect_call(tmp_path, call)
    assert not call["payload_restricted"] and call["prohibited_keys"] == ["scene"]
    # Scene edit U is allowed scene details. Historical chat remains disallowed.
    call["domain"] = "scene_edit"
    tool.inspect_call(tmp_path, call)
    assert call["payload_restricted"]
    save(path, {"request": {"messages": [{"content": '{"instruction":"edit", "history":[]}'}]}})
    tool.inspect_call(tmp_path, call)
    assert not call["payload_restricted"]


def test_page_continuations_preserve_input_and_snapshot(tool, tmp_path):
    raw = {"memory": {"pending": [{"id": "p1"}]}, "current_input": "ab", "page": {"covered_to": 1, "max_items": 1}}
    save(tmp_path / "d.json", {"request": {"messages": [{"content": json.dumps(raw)}]}})
    c = {"stage": tool.CD, "diagnostic": "d.json"}
    tool.inspect_call(tmp_path, c)
    assert c["page"]["covered_to"] == 1 and c["pending_aliases"] == ["p1"]
    calls = [dict(c, page=None), c]
    pages = [
        {"snapshot": "a", "covered_from": 0, "failure": "truncated"},
        {"snapshot": "a", "covered_from": 0, "covered_to": 1, "page_limit": 1},
        {"snapshot": "a", "covered_from": 1, "covered_to": 2, "page_limit": 1},
    ]

    def checks():
        return tool.page_checks({"snapshot": "a"}, calls, pages, "ab")

    assert tool.verdict(checks().values())
    pages[-1]["covered_from"] = 0
    assert not checks()["page_coverage"]
    pages[-1]["snapshot"] = "other"
    assert not checks()["page_snapshot"]
    c["memory_sha256"] = "stale"
    assert not checks()["same_memory_on_retry"]


def test_ledger_changes_are_role_specific_and_retirements_never_reactivate(tool):
    step = {
        "id": "p2",
        "step_uid": "b",
        "step_revision": 2,
        "origin": "pending",
        "inherited_from": "b",
        "changes": {"destination": {"ref": "r1"}},
    }
    trace = {
        "revision": {"order": ["b"], "changed": {"b": ["destination.ref"]}, "withdrawn": {"a": "skip"}},
        "segments": [
            {"step_uids": ["b"], "operation_steps": {"op1": "b"}, "route": "robot_task", "outcome": "plan_ready"}
        ],
        "steps": [step],
        "records": [{"step_uid": "b", "operation_ids": ["op1"], "roles": {"source": {"ids": [8]}}}],
    }

    def check():
        data = tool.summarize_trace(trace)
        return tool.revision_checks(data, data["steps"], data["records"])

    assert tool.verdict(check().values())
    trace["revision"]["changed"]["b"] = ["source.ref"]
    assert not check()["ledger_field_changes"]
    trace["revision"]["superseded"] = ["b"]
    assert not check()["no_retired_steps"]
    trace["segments"][0]["operation_steps"]["op1"] = "wrong"
    assert not check()["operation_lineage"]
