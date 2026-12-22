"""One entry point for disjoint fixed-history targets. No real HTTP traffic."""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

TOOL = Path(__file__).resolve().parents[1] / "scripts/fusion/dialogue_v31_fixed.py"
batch = SimpleNamespace(**runpy.run_path(str(TOOL)))
single = batch.single


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*a, **kw):
        raise AssertionError("No network allowed in fixed-history tests")

    monkeypatch.setattr(httpx.Client, "send", denied)


def model(monkeypatch, answers):
    items = iter(answers)
    requests = []

    def post(client, url, *, json, headers, timeout):
        req = httpx.Request("POST", url)
        requests.append(json)
        value = next(items)
        if isinstance(value, int):
            return httpx.Response(value, request=req)
        body = {
            "choices": [{"finish_reason": "stop", "message": {"content": single.encode(value)}}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
        }
        return httpx.Response(200, request=req, json=body)

    monkeypatch.setattr(httpx.Client, "post", post)
    return requests


def fixture(tmp_path, monkeypatch):
    source = tmp_path / "source.json"
    prefix = tmp_path / "source-run"
    output = tmp_path / "target-run"
    cases = [
        {"id": name, "turns": [[text, "Pick:" + text[1:]], ["执行了吗", "status:plan_only"], ["取消任务", "cancelled"]]}
        for name, text in (("example", "拿香蕉"), ("stress_example", "拿苹果"))
    ]
    answers = []
    for case in cases:
        answers.extend(
            [
                {"intent": "new_task", "steps": [{"id": "n1", "quote": case["turns"][0][0]}]},
                {"intent": "task_progress"},
                {"intent": "cancel"},
            ]
        )
    source.write_text(single.encode(cases), encoding="utf-8")
    flags = ["--url", "http://127.0.0.1:9999/v1", "--model", "offline-fake"]
    requests = model(monkeypatch, answers)
    single.main([str(source), str(prefix), *flags])
    assert len(requests) == 6
    return [str(source), str(output), "--prefix", str(prefix), *flags]


def answers():
    return [
        {"intent": "clarify", "question": "你想知道哪一项？"},
        {"intent": "task_progress"},
        {"intent": "cancel"},
        {"intent": "cancel"},
    ]


def test_grouped_restoration_is_not_a_chained_replay(tmp_path, monkeypatch):
    args = fixture(tmp_path, monkeypatch)
    requests = model(monkeypatch, answers())
    result = batch.main(args)
    out = Path(args[1])
    prefix = Path(args[3])
    assert len(requests) == result["selected"] == 4
    assert result["setup_turns_billed"] == 0
    assert result["cost"]["large_model_attempts"] == 4
    assert result["cost"]["tokens"] == {"prompt_tokens": 32, "completion_tokens": 8}
    first = single.driver.jsonlines(out / "turn-02/prompts.jsonl")[0]
    second = single.driver.jsonlines(out / "turn-03/prompts.jsonl")[0]
    assert first["turns"][0]["intent"] == "clarify"
    assert second["previous"] == single.driver.jsonlines(prefix / "prompts.jsonl")[0]["turns"][1]
    assert second["previous"]["intent"] == "status"
    assert second["turns"][0]["intent"] == "cancel"
    lineage = single.driver.jsonlines(out / "lineage.jsonl")
    assert len({(r["case"], r["turn"]) for r in lineage}) == 4
    for entry in lineage:
        assert batch.sha(Path(entry["previous"]["path"])) == entry["previous"]["sha256"]
        assert batch.sha(Path(entry["target"]["path"])) == entry["target"]["sha256"]
    assert batch.main([*args[:2], "--audit"]) == result
    assert batch.main([*args, "--resume"]) == result
    assert len(requests) == 4


@pytest.mark.parametrize(
    "selection,expected",
    [
        (["--turn", "*:2"], 2),
        (["--turn", "stress_example:3"], 1),
        (["--only", "^example$"], 2),
        (["--group", "stress"], 2),
    ],
)
def test_dry_run_with_subsets_never_calls_provider(tmp_path, monkeypatch, selection, expected):
    args = fixture(tmp_path, monkeypatch)
    requests = model(monkeypatch, [])
    result = batch.main([*args[:4], "--dry-run", *selection])
    assert result["mode"] == "dry-run" and result["ready"] == expected and not result["missing"]
    assert not requests
    assert not (Path(args[1]) / "turn-02").exists()


def test_missing_history_detected_before_first_request(tmp_path, monkeypatch):
    args = fixture(tmp_path, monkeypatch)
    single.checkpoint(Path(args[3]), "stress_example", 2).unlink()
    requests = model(monkeypatch, [])
    with pytest.raises(ValueError, match="Missing fixed histories"):
        batch.main(args)
    assert not requests and not Path(args[1]).exists()
    report = batch.main([*args[:4], "--dry-run"])
    assert report["missing"] == ["stress_example:3"]
    assert report["ready"] == 3


def test_resumption_after_one_interruption_counts_no_previous_inference_again(tmp_path, monkeypatch):
    args = fixture(tmp_path, monkeypatch)
    responses = answers()
    requests = model(monkeypatch, [responses[0], 503, *responses[1:]])
    with pytest.raises(RuntimeError, match="Interrupted at stress_example:2"):
        batch.main(args)
    result = batch.main([*args, "--resume"])
    assert len(requests) == 5
    assert result["cost"]["large_model_attempts"] == 4
    assert (Path(args[1]) / "turn-02/cases/stress_example/checkpoints/2.interrupted.json").is_file()
    assert batch.main([*args[:2], "--audit"]) == result


def test_original_transcript_is_part_of_fixed_history_proof(tmp_path, monkeypatch):
    args = fixture(tmp_path, monkeypatch)
    path = Path(args[3]) / "prompts.jsonl"
    records = single.driver.jsonlines(path)
    records[1]["turns"][1]["user"] = "changed after checkpoint"
    path.write_text("".join(json.dumps(rec) + "\n" for rec in records))
    requests = model(monkeypatch, [])
    with pytest.raises(ValueError, match="Wrong prefix transcript"):
        batch.main(args)
    assert not requests


def test_target_tampering_fails_read_only_audit(tmp_path, monkeypatch):
    args = fixture(tmp_path, monkeypatch)
    model(monkeypatch, answers())
    batch.main(args)
    path = Path(args[1]) / "turn-02/prompts.jsonl"
    content = single.driver.jsonlines(path)
    content[0]["turns"][0]["intent"] = "new_task"
    changed = "".join(json.dumps(rec) + "\n" for rec in content)
    path.write_text(changed)
    with pytest.raises(ValueError, match="Wrong replay checkpoint"):
        batch.main([*args[:2], "--audit"])
    assert path.read_text() == changed


def test_copy_uses_the_same_throttle_hook_as_single_turn_cli(tmp_path, monkeypatch):
    args = fixture(tmp_path, monkeypatch)
    monkeypatch.syspath_prepend(str(TOOL.parent))
    runner = tmp_path / "batch_runner.py"
    runner.write_bytes(TOOL.read_bytes())
    mod = runpy.run_path(str(runner), run_name="dialogue_v3")
    original = mod["replay_turn"]
    invoked = []

    def throttle(session, service, name, index, item):
        invoked.append((name, index))
        return original(session, service, name, index, item)

    mod["scenario"].__globals__["replay_turn"] = throttle
    model(monkeypatch, answers())
    mod["main"](args)
    assert invoked == [("example", 2), ("stress_example", 2), ("example", 3), ("stress_example", 3)]
