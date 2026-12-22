"""V3.1 offline driver tests. Intercept every HTTP call before dispatch."""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from robot_agent_brain.context_v3.contracts import Pending, RoleSet, StepOrigin
from robot_agent_brain.context_v3.manifest.state import ManifestState

TOOL = Path(__file__).resolve().parents[1] / "scripts/fusion/dialogue_v31.py"
replay = SimpleNamespace(**runpy.run_path(str(TOOL)))


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kw):
        raise AssertionError("No network is allowed during the replay test")

    monkeypatch.setattr(httpx.Client, "send", denied)


def fake_responses(monkeypatch, answers):
    pending = iter(answers)
    seen = []

    def post(client, url, *, headers, json, timeout):
        seen.append(json)
        req = httpx.Request("POST", url)
        output = next(pending)
        if isinstance(output, int):
            return httpx.Response(output, request=req)
        return httpx.Response(
            200,
            request=req,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": replay.encode(output)}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    return seen


def args(tmp, cases, directory="run"):
    source = tmp / "in.json"
    source.write_text(replay.encode(cases), encoding="utf-8")
    return [str(source), str(tmp / directory), "--url", "http://127.0.0.1:9999/v1", "--model", "fake"]


def request(*items):
    return {"intent": "new_task", "steps": [{"id": f"n{i}", "quote": s} for i, s in enumerate(items, 1)]}


def example():
    first, second = "把苹果放进篮子", "把香蕉放进托盘"
    expected = ["PickandPlace:苹果:inside:篮子", "PickandPlace:香蕉:inside:托盘"]
    case = {
        "id": "private_case",
        "photo": "private_photo",
        "turns": [
            [first + "，" + second, ",".join(expected)],
            ["顺序反过来", ",".join(reversed(expected)), {"task_link": "same"}],
            ["已经执行了吗", "status:plan_only", {"task_link": "same"}],
            ["取消任务", "cancelled", {"task_link": "same"}],
        ],
    }
    replies = [
        request(first, second),
        {"intent": "update", "steps": [{"id": "p2"}, {"id": "p1"}], "quote": "顺序反过来"},
        {"intent": "task_progress"},
        {"intent": "cancel"},
    ]
    return case, replies


def test_default_scope_and_excluded_callbacks_without_provider(tmp_path):
    case, _ = example()
    line = args(tmp_path, [case, {"id": "device", "turns": [["x", "unknown"], ["@submit", "waiting"]]}])
    summary = replay.main(line[:2])
    assert summary["excluded"] == 1
    assert summary["context_mode"] == "v3.1"
    assert summary["protocol"] == "context_decomposition.v2"
    assert summary["mode"] == "dry-run"
    assert summary["selected"] == {"cases": 1, "utterances": 4, "transitions": 3}
    assert not (tmp_path / "run/prompts.jsonl").exists()
    assert len(replay.read(tmp_path / "run/expectations.json")) == 3


def test_copied_throttled_script_preserves_global_hook_and_legacy_driver(tmp_path, monkeypatch):
    copied = tmp_path / TOOL.name
    copied.write_bytes(TOOL.read_bytes())
    monkeypatch.syspath_prepend(str(TOOL.parent))
    mod = runpy.run_path(str(copied), run_name="dialogue_v3")
    assert Path(mod["driver"].__file__).resolve() == TOOL.with_name("dialogue_v3.py")
    original = mod["driver"].replay_turn
    seen = []

    def stub(session, service, name, index, item):
        seen.append((service.config.context_mode, name, index))
        return {"index": index, "error": None, "calls": []}

    mod["scenario"].__globals__["replay_turn"] = stub
    case, _ = example()
    mod["scenario"](case, None, tmp_path / "out", through=1)
    assert seen == [("v3.1", case["id"], 1)]
    assert mod["driver"].replay_turn is original


def test_will_not_overwrite_or_use_v1_sources(tmp_path):
    case, _ = example()
    line = args(tmp_path, [case])
    old = tmp_path / "old"
    replay.write(old / "scope.json", {"protocol": "context_decomposition.v1"})
    with pytest.raises(ValueError, match="same V3.1 source"):
        replay.main([*line, "--turn", "private_case:2", "--prefix", str(old)])
    with pytest.raises(ValueError, match="No matching V3.1"):
        replay.main([line[0], str(old), "--audit"])
    with pytest.raises(ValueError, match="mix different trials"):
        replay.main([line[0], str(old), "--dry-run", "--resume"])
    assert replay.read(old / "scope.json") == {"protocol": "context_decomposition.v1"}


@pytest.mark.parametrize("kind", ["selected", "undo", "foreign", "legacy", "bound", "no_ledger"])
def test_checkpoint_cannot_supply_missing_scene_facts(kind):
    state = ManifestState(owner="owner", goal_id="g")
    step = Pending(
        key="key",
        route="robot_task",
        instruction="pick",
        origin=StepOrigin(goal_id="g", turn="1", quote="pick", span=(0, 4)),
    )
    memory = replay.driver.ConversationMemory(manifest=state, pending_context=[step])
    if kind == "selected":
        step.origin.groups["source"] = RoleSet(selected_ids=[5])
    if kind == "undo":
        state.undo["key"] = [step.model_copy(update={"scene_digest": "not-a-real-scene"})]
    if kind == "foreign":
        state.owner = "other"
    if kind == "legacy":
        state.legacy_map = {"old": "key"}
    if kind == "bound":
        step.bindings = {"source": [1]}
    if kind == "no_ledger":
        memory.manifest = None
    with pytest.raises(ValueError):
        replay.check_memory(memory, "owner")


def test_failed_turn_does_not_report_prior_as_a_new_activation(monkeypatch):
    monkeypatch.setattr(replay.driver, "replay_turn", lambda *a: {"cd": None, "error": {"code": "bad_input"}})
    session = SimpleNamespace(fusion_context={}, conversation_memory=replay.driver.ConversationMemory())
    turn = replay.replay_turn(session, None, "owner", 1, None)
    assert turn["ordered"] is None and turn["pending"] == []


def test_protocol_change_is_rejected_even_if_a_turn_was_returned(monkeypatch):
    monkeypatch.setattr(replay.driver, "replay_turn", lambda *a: {"cd": {"protocol": "context_decomposition.v1"}})
    session = SimpleNamespace(fusion_context={"cd": object()}, conversation_memory=replay.driver.ConversationMemory())
    with pytest.raises(ValueError, match="Unexpected C\\+D"):
        replay.replay_turn(session, None, "owner", 1, None)


def test_actual_services_record_order_before_prefix_and_never_bind(tmp_path, monkeypatch):
    case, replies = example()
    seen = fake_responses(monkeypatch, replies)
    line = args(tmp_path, [case])
    summary = replay.main(line)
    out = tmp_path / "run"
    assert len(seen) == 4
    assert summary["v3"]["verified_requests"] == {"context_decomposition": 4}
    assert summary["v3"]["cd"]["activated"] == 2
    assert summary["v3"]["cd"]["updates"] == 1
    assert summary["v3"]["cost"]["tokens"] == {"prompt_tokens": 44, "completion_tokens": 16}
    for private in ("private_case", "private_photo", "PickandPlace:", "task_link", "plan_only"):
        assert private not in replay.encode(seen)
    payloads = [json.loads(p["messages"][-1]["content"]) for p in seen]
    assert all(p["protocol"] == replay.PROTOCOL for p in payloads)
    assert [p["current_input"] for p in payloads] == [t[0] for t in case["turns"]]
    turns = replay.driver.jsonlines(out / "prompts.jsonl")[0]["turns"]
    prior = turns[0]["ordered"]["final"]
    order = turns[1]["ordered"]
    assert [p["id"] for p in prior] == ["n1", "n2"]
    assert [p["id"] for p in order["prior"]] == ["p1", "p2"]
    assert [p["id"] for p in order["final"]] == ["p2", "p1"]
    assert [s["key"] for s in order["final"]] == [s["key"] for s in reversed(prior)]
    assert [s["key"] for s in turns[1]["pending"]] == [s["key"] for s in order["final"]]
    assert all(not s["roles"] and not s["bindings"] and not s["canonical"] for s in order["final"])
    assert turns[1]["fixture_disposition"] == "plan_ready"
    assert turns[2]["pending"] == turns[1]["pending"] and turns[2]["fixture_disposition"] is None
    assert turns[3]["intent"] == "cancel" and not turns[3]["pending"]
    old = (out / "prompts.jsonl").read_bytes()
    assert replay.main([*line[:2], "--audit"]) == summary
    assert replay.main([*line, "--resume"]) == summary
    assert len(seen) == 4 and (out / "prompts.jsonl").read_bytes() == old
    target_seen = fake_responses(monkeypatch, [replies[1]])
    one = [*args(tmp_path, [case], "one"), "--turn", "private_case:2", "--prefix", str(out)]
    result = replay.main(one)
    assert result["lane"] == "fixed-history" and result["setup_turns"] == 0
    assert result["v3"]["cost"]["utterances"] == 1
    assert len(target_seen) == 1 and target_seen[0] == seen[1]
    trace = replay.driver.jsonlines(tmp_path / "one/prompts.jsonl")[0]
    assert trace["previous"] == turns[0] and trace["turns"][0]["ordered"] == turns[1]["ordered"]
    assert replay.main([*one[:2], "--audit"]) == result


def test_fresh_prefix_tampering_stops_before_a_second_request(tmp_path, monkeypatch):
    case, replies = example()
    seen = fake_responses(monkeypatch, [replies[0]])
    line = args(tmp_path, [case])
    replay.main([*line, "--turn", "private_case:1"])
    out = tmp_path / "run"
    path = replay.checkpoint(out, "private_case", 1)
    old = replay.read(path)
    old["turn"]["pending"] = []
    replay.write(path, old)
    one = [*args(tmp_path, [case], "next"), "--turn", "private_case:2", "--prefix", str(out)]
    with pytest.raises(ValueError, match="digest changed"):
        replay.main(one)
    assert len(seen) == 1


def test_technical_request_cache_and_cost_are_separate(tmp_path, monkeypatch):
    cases = [{"id": name, "turns": [["拿苹果", "Pick:苹果"]]} for name in ("alpha", "beta")]
    seen = fake_responses(monkeypatch, [request("拿苹果")])
    summary = replay.main([*args(tmp_path, cases), "--cache"])
    assert len(seen) == 1
    assert summary["v3"]["cost"]["cache_hits"] == 1
    assert summary["v3"]["cost"]["large_model_attempts"] == 1
    assert summary["v3"]["verified_requests"] == {"context_decomposition": 2}
    assert summary["v3"]["cd"]["activated"] == 2


def test_partial_decode_keeps_the_prior_and_does_not_submit(tmp_path, monkeypatch):
    case, replies = example()
    bad = {"intent": "update", "steps": [{"id": "p2"}], "quote": case["turns"][1][0]}
    seen = fake_responses(monkeypatch, [replies[0], bad, bad])
    line = args(tmp_path, [case])
    result = replay.main([*line, "--turn", "private_case:2"])
    assert len(seen) == 3
    assert result["v3"]["cd"]["first_attempt_failed"] == 1
    assert result["v3"]["cost"]["large_model_attempts"] == 2
    assert result["v3"]["including_setup_cost"]["large_model_attempts"] == 3
    turns = replay.driver.jsonlines(tmp_path / "run/prompts.jsonl")[0]["turns"]
    assert not turns[1]["ordered"]["activated"]
    assert turns[1]["cd"] is None and turns[1]["rejected_cd"]["decision"]["intent"] == "unparsed"
    assert turns[1]["pending"] == turns[0]["pending"]
    assert not turns[1]["fixture_disposition"]
    assert turns[1]["service_error"] or turns[1]["error"]


def test_infrastructure_failure_is_resumable_without_repeating_history(tmp_path, monkeypatch):
    case, replies = example()
    line = [*args(tmp_path, [case]), "--turn", "private_case:2"]
    seen = fake_responses(monkeypatch, [replies[0], 503, replies[1]])
    with pytest.raises(RuntimeError, match="Interrupted at private_case:2"):
        replay.main(line)
    assert (tmp_path / "run/cases/private_case/checkpoints/2.interrupted.json").is_file()
    result = replay.main([*line, "--resume"])
    assert result["v3"]["cd"]["activated"] == 1
    assert len(seen) == 3


def test_history_keeps_direction_when_supplying_distance_no_u(tmp_path, monkeypatch):
    user = ["把香蕉放到锅左边", "改到右边", "间隔五厘米"]
    labels = ["PickandPlace:香蕉:left_of:锅", "PickandPlace:香蕉:right_of:锅", "PickandPlace:香蕉:right_of:锅:5cm"]
    case = {"id": "measure", "turns": [[u, l] for u, l in zip(user, labels)]}

    def modify(quote, **delta):
        return {"intent": "update", "steps": [{"id": "p1", "edit": {"destination": delta}, "quote": quote}]}

    seen = fake_responses(
        monkeypatch, [request(user[0]), modify(user[1], relation="right_of"), modify(user[2], distance="五厘米")]
    )
    result = replay.main(args(tmp_path, [case]))
    assert len(seen) == 3
    assert result["v3"]["cd"]["edited_steps"] == 2
    turns = replay.driver.jsonlines(tmp_path / "run/prompts.jsonl")[0]["turns"]
    final = turns[-1]["ordered"]["final"][0]
    assert final["conditions"] == {"destination.relation": "right_of", "destination.distance": "五厘米"}
    assert final["key"] == turns[0]["pending"][0]["key"]
    assert not final["canonical"] and not final["roles"]
    assert not any("effect" in t for t in turns)


def test_withdrawal_keeps_other_identity_and_evidence(tmp_path, monkeypatch):
    case, replies = example()
    last = "第二步不用了"
    case["turns"] = case["turns"][:1] + [[last, "PickandPlace:苹果:inside:篮子"]]
    removed = [{"id": "p2", "quote": last}]
    fake_responses(monkeypatch, [replies[0], {"intent": "update", "steps": [{"id": "p1"}], "removed": removed}])
    summary = replay.main(args(tmp_path, [case]))
    first, second = replay.driver.jsonlines(tmp_path / "run/prompts.jsonl")[0]["turns"]
    assert summary["v3"]["cd"]["withdrawals"] == 1
    assert second["ordered"]["removed"] == removed
    assert second["pending"] == first["pending"][:1]
    assert second["ledger"]["latest"]["withdrawn"] == {first["pending"][1]["key"]: last}


def test_incomplete_source_error_is_not_credited_as_a_question(tmp_path, monkeypatch):
    case = {"id": "only", "turns": [["先拿苹果，再拿梨", "Pick:苹果,Pick:梨"]]}
    fake_responses(monkeypatch, [request("先拿苹果"), request("先拿苹果")])
    result = replay.main(args(tmp_path, [case]))
    turn = replay.driver.jsonlines(tmp_path / "run/prompts.jsonl")[0]["turns"][0]
    assert result["v3"]["cd"]["no_validated_decision"] == 1
    assert turn["cd"] is None and turn["intent"] is None
    assert not turn["fixture_disposition"] and not turn["ordered"]["activated"]
    assert turn["rejected_cd"]["failure"]


def test_audit_rejects_wrong_protocol_on_original_request(tmp_path, monkeypatch):
    case = {"id": "only", "turns": [["拿苹果", "Pick:苹果"]]}
    fake_responses(monkeypatch, [request("拿苹果")])
    cmd = args(tmp_path, [case])
    replay.main(cmd)
    (path,) = (tmp_path / "run/diagnostics/context_decomposition").glob("*.json")
    packet = replay.read(path)
    message = packet["request"]["messages"][-1]
    body = json.loads(message["content"])
    body["protocol"] = "context_decomposition.v1"
    message["content"] = replay.encode(body)
    replay.write(path, packet)
    with pytest.raises(ValueError, match="V3.1 no-scene projection"):
        replay.main([*cmd[:2], "--audit"])
