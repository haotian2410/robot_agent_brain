"""No model or web service. Exercise real C+D parsing, projection and recording."""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

TOOL = Path(__file__).resolve().parents[1] / "scripts/fusion/dialogue_v3.py"
replay = SimpleNamespace(**runpy.run_path(str(TOOL)))


def action(text, intent="new_task", completed=None):
    step = {"source_text": text}
    if completed:
        step["instruction"] = completed
    return {"intent": intent, "steps": [step]}


def fake_http(monkeypatch, answers):
    """Capture each production wire request before returning a canned JSON answer."""
    pending = iter(answers)
    requests = []

    def post(self, url, *, json, headers, timeout):
        requests.append(json)
        request = httpx.Request("POST", url)
        answer = next(pending)
        if isinstance(answer, int):
            return httpx.Response(answer, request=request)
        body = {
            "choices": [{"message": {"content": replay.encode(answer)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 17, "completion_tokens": 3, "total_tokens": 20},
        }
        return httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(httpx.Client, "post", post)
    return requests


def run_args(tmp_path, cases, name="run"):
    source = tmp_path / "source.json"
    source.write_text(replay.encode(cases), encoding="utf-8")
    return [str(source), str(tmp_path / name), "--url", "http://127.0.0.1:9999/v1", "--model", "fake"]


def test_projection_uses_only_prior_dispositions_and_never_creates_binding(tmp_path, monkeypatch):
    source = "把苹果放到托盘里"
    case = {
        "id": "private_case",
        "photo": "secret_photo",
        "turns": [
            [source, "needs_clarification"],
            ["左边的", "PickandPlace:apple_B:inside:tray_A", {"task_link": "same"}],
            ["香蕉也一样", "~PickandPlace:apple_B:inside:tray_A,PickandPlace:banana_A:inside:tray_A"],
            ["Did you do that already?", "status:plan_only"],
            ["取消任务", "cancelled"],
            ["左边那个", "needs_clarification", {"photo": "secret_view"}],
        ],
    }
    answers = [
        action(source),
        action("左边的", "continue", "把左边的苹果放到托盘里"),
        action("香蕉也一样", "append", "把香蕉放到托盘里"),
        {"intent": "status"},
        {"intent": "cancel"},
        {"intent": "clarify", "question": "要执行什么动作？"},
    ]
    requests = fake_http(monkeypatch, answers)
    args = run_args(tmp_path, [case])
    summary = replay.main(args)
    out = tmp_path / "run"
    assert summary["transitions"] == 5
    assert summary["v3"]["cost"]["stages"] == {"context_decomposition": 6}
    assert summary["v3"]["cd"]["complete_source_coverage"] == summary["v3"]["cd"]["step_decisions"] == 3
    assert summary["v3"]["assessment"] == {"language_evidence": 4, "needs_scene": 1}
    assert len(requests) == 6
    bodies = [json.loads(packet["messages"][1]["content"]) for packet in requests]
    assert [b["current_input"] for b in bodies] == [t[0] for t in case["turns"]]
    assert "en-US" in requests[3]["messages"][0]["content"]
    assert all(
        value not in replay.encode(requests)
        for value in (
            "apple_B",
            "tray_A",
            "secret_photo",
            "secret_view",
            "private_case",
            "task_link",
            "plan_only",
            "needs_clarification",
            "No robot motion was executed",
        )
    )
    for b in bodies:
        assert b["protocol"] == "context_decomposition.v1"
        assert not b["memory"]["references"] and not b["memory"]["holding"]
        assert not b["memory"]["completed_steps"]
    assert bodies[0]["memory"]["task_status"] == "empty"
    assert bodies[1]["memory"]["task_status"] == "waiting_user"
    assert bodies[1]["memory"]["remaining_steps"] == [source]
    assert bodies[2]["memory"]["remaining_steps"] == ["把左边的苹果放到托盘里"]
    assert bodies[3]["memory"]["remaining_steps"] == bodies[4]["memory"]["remaining_steps"]
    assert bodies[3]["memory"]["task_status"] == "planned_only"
    assert bodies[5]["memory"]["remaining_steps"] == []
    turns = replay.jsonlines(out / "prompts.jsonl")[0]["turns"]
    assert [s["origin"] for s in turns[2]["cd"]["steps"]] == ["pending", "current"]
    assert turns[3]["intent"] == "status" and turns[3]["fixture_disposition"] is None
    assert turns[4]["lifecycle"] == "cancelled" and not turns[4]["pending"]
    memory, _ = replay.load_checkpoint(out, case, 6)
    assert len(memory.recent_turns) == 5 and not memory.goals.confirmed
    assert all(not turn.executed and not turn.scene_after for turn in memory.recent_turns)
    journal = replay.read(out / "cases/private_case/conversation/turns/web-2.json")
    assert journal["pending_context"][0]["canonical"] is None
    assert journal["turn"]["effect_evidence"]["holding_state"] == "unknown"
    assert len(list((out / "diagnostics/context_decomposition").glob("*.json"))) == 6


def test_step_result_is_unresolved_until_real_execution(tmp_path, monkeypatch):
    first, second = "拿起苹果", "把它放在托盘里"
    case = {"id": "links", "turns": [[f"{first}，再{second}", "PickandPlace:苹果:inside:托盘"]]}
    response = {
        "intent": "new_task",
        "steps": [{"source_text": first}, {"source_text": second}],
        "links": [{"step": 2, "from_step": 1, "role": "source"}],
    }
    fake_http(monkeypatch, [response])
    replay.main(run_args(tmp_path, [case]))
    memory, record = replay.load_checkpoint(tmp_path / "run", case, 1)
    assert record["error"] is None
    assert len(record["cd"]["decision"]["steps"]) == 2
    assert memory.pending_context[1].depends_on == {"source": memory.pending_context[0].key}
    assert not memory.pending_context[1].grants and not memory.pending_context[1].bindings


def test_retry_invalid_reply_never_becomes_a_default_status(tmp_path, monkeypatch):
    first, second = "拿起苹果", "改拿香蕉"
    case = {"id": "invalid", "turns": [[first, "Pick:苹果"], [second, "Pick:香蕉"]]}
    denied = action(second, "revise", "拿起香蕉")
    denied["steps"][0]["references"] = {"confirmed.held": "source"}
    requests = fake_http(monkeypatch, [action(first), denied, denied])
    summary = replay.main([*run_args(tmp_path, [case]), "--cache"])
    assert len(requests) == 3
    assert summary["v3"]["assessment"] == {"error": 1}
    assert summary["v3"]["intents"] == {"invalid": 1}
    memory, record = replay.load_checkpoint(tmp_path / "run", case, 2)
    assert record["error"]["code"] == "context_decomposition_invalid"
    assert len(record["pages"]) == 2 and not record["fixture_disposition"]
    assert memory.pending_context[0].instruction == first
    assert len(list((tmp_path / "run/cache").glob("*.json"))) == 1


def test_cache_uses_entire_projection_and_resume_audit_cost_nothing(tmp_path, monkeypatch):
    first = "拿起苹果"
    second = "左边那个"
    cases = [
        {"id": name, "turns": [[first, label], [second, "Pick:apple_B"]], "photo": "fixture:f008"}
        for name, label in [("A", "needs_clarification"), ("B", "Pick:apple_A")]
    ]
    args = [*run_args(tmp_path, cases), "--cache"]
    requests = fake_http(
        monkeypatch,
        [action(first), action(second, "continue", "拿起左边的苹果"), action(second, "revise", "拿起左边的苹果")],
    )
    measured = replay.main(args)
    assert len(requests) == 3
    assert measured["v3"]["cost"]["cache_hits"] == 1
    assert measured["v3"]["cost"]["tokens"] == {"prompt_tokens": 51, "completion_tokens": 9}
    assert measured["v3"]["assessment"] == {"language_evidence": 2}
    calls = [replay.read(path)["call"] for path in (tmp_path / "run/diagnostics/context_decomposition").glob("*.json")]
    assert len(calls) == 4 and sum("cached_from" in c for c in calls) == 1
    assert {c["cached_from"] for c in calls if "cached_from" in c} <= {c["request_id"] for c in calls}
    assert replay.main([*args, "--resume"]) == measured
    assert replay.main([*args[:2], "--audit"]) == measured
    with pytest.raises(ValueError, match="mix different trials"):
        replay.main([*args, "--resume", "--budget", "100"])
    requests = fake_http(monkeypatch, [action(second, "continue", "拿起左边的苹果")])
    one = replay.main([*run_args(tmp_path, cases, "single"), "--turn", "A:2", "--prefix", args[1]])
    assert len(requests) == one["transitions"] == one["v3"]["cost"]["utterances"] == 1
    assert one["selected"]["utterances"] == 1 and one["setup_turns"] == 0
    assert json.loads(requests[0]["messages"][1]["content"])["memory"]["task_status"] == "waiting_user"
    wrong_case = {"id": "A", "turns": [["不同的问题", "needs_clarification"], cases[0]["turns"][1]]}
    with pytest.raises(ValueError, match="does not match"):
        replay.load_checkpoint(tmp_path / "run", wrong_case, 1)


def test_interrupt_and_resume_do_not_replay_prior_calls(tmp_path, monkeypatch):
    case = {"id": "retry", "turns": [["拿起苹果", "Pick:苹果"], ["取消", "cancelled"]]}
    args = run_args(tmp_path, [case])
    requests = fake_http(monkeypatch, [action("拿起苹果"), 503, {"intent": "cancel"}])
    with pytest.raises(RuntimeError, match="Interrupted at retry:2"):
        replay.main(args)
    assert (tmp_path / "run/cases/retry/checkpoints/2.interrupted.json").is_file()
    assert replay.main([*args, "--resume"])["v3"]["assessment"] == {"language_evidence": 1}
    assert len(requests) == 3


def test_audit_rejects_wrong_request_and_nonempty_authority(tmp_path, monkeypatch):
    case = {"id": "check", "turns": [["拿起苹果", "Pick:苹果"]]}
    args = run_args(tmp_path, [case])
    fake_http(monkeypatch, [action("拿起苹果")])
    summary = replay.main(args)
    assert summary["v3"]["verified_requests"] == {"context_decomposition": 1}
    (path,) = (tmp_path / "run/diagnostics/context_decomposition").glob("*.json")
    content = replay.read(path)
    message = content["request"]["messages"][-1]
    body = json.loads(message["content"])
    body["memory"]["holding"] = {"single": "apple"}
    message["content"] = replay.encode(body)
    replay.durable_json(path, content)
    with pytest.raises(ValueError, match="Wrong projected language input"):
        replay.main([*args[:2], "--audit"])
    cp = replay.checkpoint(tmp_path / "run", "check", 1)
    data = replay.read(cp)
    data["memory"]["recent_turns"][0]["executed"] = True
    replay.durable_json(cp, data)
    with pytest.raises(ValueError, match="Unexpected authority"):
        replay.load_checkpoint(tmp_path / "run", case, 1)


def test_router_refusal_separate_from_validated_cd_and_injected_history(tmp_path, monkeypatch):
    first = "拿起苹果"
    second = "拿起香蕉"
    case = {"id": "routed", "turns": [[first, "Pick:苹果"], [second, "Pick:香蕉"]]}
    args = [*run_args(tmp_path, [case]), "--router-url", "http://127.0.0.1:9998/v1"]
    requests = fake_http(monkeypatch, [action(first), {"r": "1R"}, action(second), {"r": "1?"}])
    summary = replay.main(args)
    assert len(requests) == 4
    assert summary["v3"]["assessment"] == {"blocked": 1}
    assert summary["v3"]["cost"]["stages"] == {"context_decomposition": 2, "decision_router": 2}
    assert summary["v3"]["cd"]["step_decisions"] == 2 and summary["v3"]["cd"]["compiled"] == 1
    memory, record = replay.load_checkpoint(tmp_path / "run", case, 2)
    assert record["intent"] == "new_task" and not record["fixture_disposition"]
    assert memory.goals.current_goal == first
    assert first not in requests[-1]["messages"][-1]["content"]


def test_single_target_setup_cost_and_photo_status_are_separate(tmp_path, monkeypatch):
    case = {
        "id": "stress_change",
        "turns": [
            ["拿起苹果", "Pick:苹果"],
            ["计划执行完了吗", "needs_clarification", {"photo": "another", "task_link": "same"}],
            ["改拿香蕉", "Pick:香蕉"],
        ],
    }
    args = run_args(tmp_path, [case, {"id": "other", "turns": [["取消", "cancelled"]]}])
    fake_http(monkeypatch, [action("拿起苹果"), {"intent": "status"}])
    summary = replay.main([*args, "--group", "stress", "--turn", "stress_change:2"])
    assert summary["selected"] == {"cases": 1, "utterances": 1, "transitions": 1}
    assert summary["v3"]["assessment"] == {"protocol_difference": 1}
    assert summary["setup_turns"] == 1
    assert summary["v3"]["cost"]["large_model_attempts"] == 1
    assert summary["v3"]["including_setup_cost"]["large_model_attempts"] == 2


def test_offline_join_preserves_v2_grade_and_flags_wrong_order(tmp_path, monkeypatch):
    original = "先把香蕉放到篮子里，再把苹果放到托盘里"
    command = "两样东西的目的地对调一下，顺序别变"
    expected = "PickandPlace:banana_A:inside:tray_A,PickandPlace:apple_A:inside:basket_A"
    wrong = "把苹果放到托盘里，然后把香蕉放到篮子里"
    cases = [
        {"id": "swap", "photo": "fixture:s101", "turns": [[original, "plan"], [command, expected]]},
        {"id": "pending", "turns": [["打开门", "Open:门"], ["@submit", "waiting_control"]]},
    ]
    baseline = tmp_path / "baseline"
    baseline.mkdir()
    turns = [
        {
            "index": i,
            "user": text,
            "original_expected": label,
            "effective": goal,
            "intent": tag,
            "current_goal": goal,
            "goal_id": "web-1",
            "language_reply": None,
            "error": None,
            "seconds": 0.2,
            "calls": [],
            "queued": [],
        }
        for i, text, label, goal, tag in [
            (1, original, "plan", original, "new_task"),
            (2, command, expected, wrong, "revise"),
        ]
    ]
    (baseline / "prompts.jsonl").write_text(replay.encode({"case": "swap", "turns": turns}), encoding="utf-8")
    row = {
        "turn": 2,
        "case": "swap",
        "idx": 42,
        "user": command,
        "original_expected": expected,
        "target": wrong,
        "intent": "revise",
        "result": "ok",
    }
    replay.durable_json(baseline / "language_check.json", [row])
    args = run_args(tmp_path, cases)
    fake_http(monkeypatch, [])
    summary = replay.main([*args[:2], "--dry-run", "--baseline", str(baseline)])
    assert summary["excluded"] == 1
    assert summary["transitions"] == 1 and "v3" not in summary
    assert summary["v2"]["published"] == {"ok": 1} and not summary["v2"]["marker_drift"]
    assert summary["v2"]["assessment"] == {"review": 1}
    joined = replay.read(tmp_path / "run/expectations.json")[0]["v2"]
    assert "subject_order" in joined["reasons"] and joined["published_idx"] == 42
    correct = "两样东西，先把香蕉放到托盘里，然后把苹果放到篮子里"
    fake_http(monkeypatch, [action(original), action(command, "revise", correct)])
    compared = replay.main([*run_args(tmp_path, cases, "paired"), "--baseline", str(baseline)])
    assert compared["paired"]["assessment"] == {"review -> language_evidence": 1}
    replay.durable_json(baseline / "language_check.json", [{**row, "user": "stale input"}])
    with pytest.raises(ValueError, match="V2 annotation mismatch"):
        replay.baseline(baseline, cases[:1])


@pytest.mark.parametrize(
    ("expected", "text", "reason"),
    [
        ("PickandPlace:杯子:right_of:毛巾:5cm", "把杯子放在毛巾右边，留五十毫米", None),
        ("PickandPlace:杯子:right_of:毛巾:5cm", "把杯子放在毛巾右边，留五毫米", "distance"),
        ("PickandPlace:杯子:right_of:毛巾", "把杯子放在毛巾右边，留5厘米", "distance"),
        ("PickandPlace:apple_B:inside:tray_A", "把右边的苹果放进托盘", "subject:apple_B"),
        ("PickandPlace:apple_B:inside:tray_A", "把左边的苹果放进篮子", "destination:tray_A"),
        ("PickandPlace:香蕉:inside:抽屉", "Put the banana in the drawer, then close it.", "close_count"),
        ("PickandPlace:香蕉:inside:抽屉", "把香蕉放进抽屉，不用关", None),
        ("PickandPlace:香蕉:inside:抽屉,Close:抽屉", "把香蕉放进抽屉，不用关", "close_count"),
        ("PickandPlace:香蕉:inside:抽屉,Close:抽屉", "关上抽屉，再把香蕉放进抽屉", "close_order"),
    ],
)
def test_independent_evidence_probes(expected, text, reason):
    reasons = replay.probes(expected, text, "fixture:f008")
    assert (reason in reasons) if reason else not reasons
