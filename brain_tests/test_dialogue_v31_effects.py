"""Offline typed-U effect sidecars. No sockets, scene, grounding or control."""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

TOOL = Path(__file__).resolve().parents[1] / "scripts/fusion/dialogue_v31_effects.py"
m = SimpleNamespace(**runpy.run_path(str(TOOL)))
URL = "http://127.0.0.1:9999/v1"
LOCAL = ["--url", URL, "--model", "fake"]
U = [*LOCAL, "--model-sha256", "1" * 64]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*a, **kw):
        raise AssertionError("No network in tests")

    monkeypatch.setattr(httpx.Client, "send", denied)


def model(monkeypatch, answers):
    items = iter(answers)
    seen = []

    def post(client, url, *, json, headers, timeout):
        assert url == URL + "/chat/completions"
        request = httpx.Request("POST", url)
        seen.append(json)
        value = next(items)
        if isinstance(value, int):
            return httpx.Response(value, request=request)
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": m.encode(value)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 7},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    return seen


def source(tmp_path, monkeypatch, turns, replies, family="B"):
    """Exercise the production C+D recorder with a tiny frozen set."""
    path = tmp_path / "source.json"
    f = tmp_path / "frozen"
    name = "private_case"
    case = {"id": name, "photo": "secret_photo", "turns": turns}
    path.write_text(m.encode([case]), encoding="utf-8")
    run = tmp_path / "run"
    requests = model(monkeypatch, replies)
    m.single.main([str(path), str(run), *LOCAL])
    assert len(requests) == len(turns)
    m.write(f / "manifest.json", {"fake": True})
    records = [
        {
            "case": name,
            "turn": n,
            "family": family,
            "prior_label": turns[n - 2][1],
            "expected": m.audit.annotation(turns[n - 1][1]),
            "original_expected": turns[n - 1][1],
        }
        for n in range(2, len(turns) + 1)
    ]
    monkeypatch.setattr(m.audit, "SOURCE_SHA", m.sha(path))
    monkeypatch.setattr(m.audit, "frozen_rows", lambda folder: ({name: case}, records, {}))
    return [str(run), str(tmp_path / "effects"), "--frozen", str(f)]


def new(*items):
    return {"intent": "new_task", "steps": [{"id": f"n{i}", "quote": s} for i, s in enumerate(items, 1)]}


def modify(text, **fields):
    return {"intent": "update", "steps": [{"id": "p1", "edit": {"destination": fields}, "quote": text}]}


def placement(tmp_path, monkeypatch, *, label="PickandPlace:香蕉:right_of:锅", basis=None):
    initial, shift, distance = "把香蕉放到锅左边", "改到右边", "间隔五厘米"
    turns = [[initial, "PickandPlace:香蕉:left_of:锅"], [shift, label], [distance, label + ":5cm"]]
    edits = {"distance": "五厘米"}
    if basis:
        edits["basis"] = basis
    return source(
        tmp_path, monkeypatch, turns, [new(initial), modify(shift, relation="right_of"), modify(distance, **edits)]
    )


def transfer(src, dst, relation, **kw):
    kind = "container_interior" if relation == "inside" else "relative_object"
    return {"op": "pick_and_place", "sr": src, "ds": dst, "pt": {"ki": kind, "rl": relation}, "dp": [], **kw}


def raw(entities, operations):
    return {
        "v": m.fusion_roles.VERSION,
        "k": "robot_task",
        "s": "accepted",
        "e": [{"id": key, "n": name, "c": cat, "al": [word], "ct": 1} for key, name, cat, word in entities],
        "o": operations,
    }


def original():
    return raw([("s", "banana", "object", "香蕉"), ("d", "pot", "container", "锅")], [transfer("s", "d", "left_of")])


def proof(tmp_path, n=2):
    return m.read(tmp_path / "effects" / "proofs" / f"private_case-{n}.json")


def test_production_deferred_edit_uses_unchanged_base_grammar_and_preserves_receipts(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch)
    before = (Path(args[0]) / "prompts.jsonl").read_bytes()
    posts = model(monkeypatch, [original()])
    report = m.main([*args, *U])
    assert report["counts"] == {"match": 2}
    assert report["requests"] == {"http": 1, "hits": 3}
    assert len(posts) == 1
    assert json.loads(posts[0]["messages"][-1]["content"]) == {"instruction": "把香蕉放到锅左边", "step_references": {}}
    for term in (
        "secret_photo",
        "private_case",
        "PickandPlace:",
        "改到右边",
        "间隔五厘米",
        "asset_catalog",
        "task_memory",
    ):
        assert term not in m.encode(posts)
    old, last = proof(tmp_path), proof(tmp_path, 3)
    assert last["prior"]["operations"] == old["operations"]
    assert old["operations"][0]["relation"] == "right_of"
    assert last["operations"] == [
        {"action": "PickandPlace", "source": "香蕉", "destination": "锅", "relation": "right_of", "distance_mm": 50}
    ]
    assert last["delta"]["risks"] == [] and not last["confirmed"] and not last["executed"]
    assert (
        last["typed"]["requests"][0]["parsed"]["task_intent"]["operations"][0]["placement_target"]["relation"]
        == "left_of"
    )
    after = last["typed"]["result"]["task_intent"]["operations"][0]["placement_target"]
    assert after["relation"] == "right_of" and after["offset"]["measurement"]["phrase"] == "五厘米"
    a = last["typed"]["requests"][0]["attempts"][0]
    data = m.read(Path(args[1]) / a["path"])
    assert json.loads(data["response"]) == original() and "cached_from" in data["call"]["cache"]
    assert m.sha(Path(args[1]) / a["path"]) == a["sha256"]
    assert m.sha(Path(a["cache"]["path"])) == a["cache"]["sha256"]
    assert (Path(args[0]) / "prompts.jsonl").read_bytes() == before
    effects = m.audit.lines(Path(args[1]) / "effects.jsonl")
    assert [r["turn"] for r in effects] == [2, 3]
    assert m.sha(Path(args[1]) / effects[0]["path"]) == effects[0]["sha256"]
    with pytest.raises(ValueError, match="fresh output"):
        m.main([*args, *U])


def test_dry_run_default_preflights_without_u(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch)
    assert not model(monkeypatch, [])
    result = m.main(args)
    assert result["requests"] == {"estimated": 4, "distinct": 1}
    assert result["counts"] == {"eligible": 2}
    assert not (Path(args[1]) / "effects.jsonl").exists()


def test_auxiliary_evidence_does_not_hide_actual_conflict(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch, label="PickandPlace:苹果:right_of:锅")
    model(monkeypatch, [original()])
    summary = m.main([*args, *U, "--turn", "private_case:2"])
    assert summary["counts"] == {"conflict": 1}
    assert proof(tmp_path)["complete"] and proof(tmp_path)["operations"][0]["source"] == "香蕉"
    assert len(m.audit.lines(Path(args[1]) / "effects.jsonl")) == 1


def test_prior_wrong_anchor_or_missing_typed_result_cannot_count_as_change(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch)
    answer = original()
    answer["o"][0]["pt"]["rl"] = "right_of"
    model(monkeypatch, [answer])
    result = m.main([*args, *U, "--turn", "private_case:2"])
    assert result["counts"] == {"partial": 1}
    assert "prior_conflict" in proof(tmp_path)["risks"]
    assert m.audit.lines(Path(args[1]) / "effects.jsonl") == []


def close_fixture(tmp_path, monkeypatch, *, hidden_open=False, withdraw=False):
    text, closing = "把玉米放进抽屉里", "放完之后顺手关上"
    first = "PickandPlace:玉米:inside:抽屉"
    if hidden_open:
        first = "Open:抽屉," + first
    last = first + ",Close:抽屉"
    if withdraw:
        old = new(text, closing)
        old["steps"][1].update(refs={"target": "n1.destination"}, after=["n1"])
        removal = "最后一步不用关了"
        update = {"intent": "update", "steps": [{"id": "p1"}], "removed": [{"id": "p2", "quote": removal}]}
        return source(tmp_path, monkeypatch, [[text + "，" + closing, last], [removal, first]], [old, update], "C")
    update = {
        "intent": "update",
        "steps": [{"id": "p1"}, {"id": "n1", "quote": closing, "refs": {"target": "p1.destination"}, "after": ["p1"]}],
    }
    return source(tmp_path, monkeypatch, [[text, first], [closing, last]], [new(text), update], "C")


def close_raw():
    units = [("a", "corn", "object", "玉米"), ("d", "drawer", "container", "抽屉")]
    return [
        raw(units, [transfer("a", "d", "inside")]),
        raw(units, [transfer("a", "d", "inside", si="u1"), {"op": "close", "si": "u2", "t": "d", "dp": []}]),
    ]


@pytest.mark.parametrize("withdraw", [True, False])
def test_native_close_append_and_withdraw_require_actual_target_and_prior(tmp_path, monkeypatch, withdraw):
    args = close_fixture(tmp_path, monkeypatch, withdraw=withdraw)
    answers = close_raw()
    posts = model(monkeypatch, answers[::-1] if withdraw else answers)
    result = m.main([*args, *U])
    assert result["counts"] == {"match": 1}, result
    assert len(posts) == 2
    p = proof(tmp_path)
    assert len(p["delta"]["removed" if withdraw else "added"]) == 1
    assert [op["action"] for op in p["operations"]] == (["PickandPlace"] if withdraw else ["PickandPlace", "Close"])
    multi = p["prior" if withdraw else "current"]["observations"]
    assert multi[0]["uid"] != multi[1]["uid"] and multi[0]["ids"]["destination"] == multi[1]["ids"]["source"]


def test_closed_fixture_never_supplies_implicit_open_to_u_or_to_grader(tmp_path, monkeypatch):
    args = close_fixture(tmp_path, monkeypatch, hidden_open=True)
    model(monkeypatch, close_raw())
    result = m.main([*args, *U])
    assert result["counts"] == {"partial": 1}
    p = proof(tmp_path)
    assert not p["complete"] and p["operations"] is None
    assert p["current"]["reason"] == "opening_requires_scene"
    assert p["current"]["without_open"] == "match"
    assert not m.audit.lines(Path(args[1]) / "effects.jsonl")


def test_native_dependency_guard_blocks_same_name_distinct_symbols(tmp_path, monkeypatch):
    args = close_fixture(tmp_path, monkeypatch)
    answers = close_raw()
    answers[1]["e"].append({**answers[1]["e"][1], "id": "d2"})
    answers[1]["o"][1]["t"] = "d2"
    model(monkeypatch, answers)
    result = m.main([*args, *U])
    assert result["counts"] == {"partial": 1}
    p = proof(tmp_path)
    assert not p["typed"]["accepted"]
    assert p["typed"]["reason"] == "context_intra_segment_identity_conflict"


def swap(tmp_path, monkeypatch):
    a, b = "把苹果放进篮子", "把香蕉放进托盘"
    first, second = "PickandPlace:苹果:inside:筐", "PickandPlace:香蕉:inside:托盘"
    text = "顺序反过来"
    turns = [[a + "，" + b, first + "," + second], [text, second + "," + first]]
    replies = [new(a, b), {"intent": "update", "quote": text, "steps": [{"id": "p2"}, {"id": "p1"}]}]
    return source(tmp_path, monkeypatch, turns, replies, "D")


def swap_raw():
    e = [
        ("a", "apple", "object", "苹果"),
        ("b", "basket", "container", "篮子"),
        ("c", "banana", "object", "香蕉"),
        ("d", "tray", "container", "托盘"),
    ]
    return [
        raw(e, [transfer("a", "b", "inside", si="u1"), transfer("c", "d", "inside", si="u2")]),
        raw(e, [transfer("c", "d", "inside", si="u1"), transfer("a", "b", "inside", si="u2")]),
    ]


@pytest.mark.parametrize("mistake", [None, "role", "duplicate", "order", "changed_filter"])
def test_reorder_checks_ownership_all_targets_and_unchanged_fields(tmp_path, monkeypatch, mistake):
    args = swap(tmp_path, monkeypatch)
    answers = swap_raw()
    if mistake == "role":
        answers[1]["o"][0]["ds"] = "b"
    elif mistake == "duplicate":
        answers[1]["o"][1]["si"] = "u1"
    elif mistake == "order":
        answers[1] = answers[0]
    elif mistake == "changed_filter":
        answers[1]["e"][0]["ct"] = 2
    posts = model(monkeypatch, answers)
    result = m.main([*args, *U])
    assert len(posts) == 2
    bodies = [json.loads(post["messages"][-1]["content"]) for post in posts]
    assert list(bodies[0]["step_units"].values()) == list(reversed(list(bodies[1]["step_units"].values())))
    assert all(set(body) == {"instruction", "step_units", "step_references"} for body in bodies)
    p = proof(tmp_path)
    if not mistake:
        assert result["counts"] == {"match": 1}
        assert p["delta"]["after"] == p["delta"]["before"][::-1]
        assert [op["destination"] for op in p["operations"]] == ["托盘", "筐"]
    elif mistake == "duplicate":
        assert not p["complete"] and p["typed"]["reason"] == "context_operation_order_invalid"
    elif mistake == "changed_filter":
        assert not p["complete"]
    else:
        assert result["counts"] == {"conflict": 1}
        assert "retained_role_or_action_changed" in p["risks"]


def repeat(args, directory):
    return [args[0], str(Path(args[1]).parent / directory), *args[2:]]


def test_reuse_is_exact_revalidated_and_pinned_to_model_response_and_input(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch)
    cache = tmp_path / "cache"
    flags = ["--cache", str(cache), "--turn", "private_case:2"]
    posts = model(monkeypatch, [original()])
    first = m.main([*args, *U, *flags])
    assert first["requests"] == {"http": 1, "hits": 1}
    counted = []
    original_u = m.QwenHTTPProvider.understand_turn

    def validated(self, request):
        counted.append(request.instruction)
        return original_u(self, request)

    monkeypatch.setattr(m.QwenHTTPProvider, "understand_turn", validated)
    second = m.main([*repeat(args, "again"), *U, *flags, "--cache-only"])
    assert second["counts"] == first["counts"] and second["requests"] == {"hits": 2}
    assert len(posts) == 1 and len(counted) == 2
    mismatch = m.main([*repeat(args, "other"), *U[:-1], "2" * 64, *flags, "--cache-only"])
    assert mismatch["requests"] == {"misses_offline": 2} and mismatch["counts"] == {"partial": 1}
    assert m.audit.lines(tmp_path / "other/effects.jsonl") == []
    assert len(posts) == 1
    (entry_path,) = cache.glob("*.json")
    data = m.read(entry_path)
    data["response"]["choices"][0]["message"]["content"] = "different"
    m.write(entry_path, data)
    with pytest.raises(RuntimeError, match="cache integrity"):
        m.main([*repeat(args, "corrupt"), *U, *flags, "--cache-only"])


def test_no_source_mutation_and_never_submit_after_damaged_checkpoint(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch)
    path = m.single.checkpoint(Path(args[0]), "private_case", 3)
    data = m.read(path)
    data["turn"]["ordered"]["final"][0]["instruction"] = "tampered"
    m.write(path, data)
    posts = model(monkeypatch, [])
    with pytest.raises(ValueError, match="Checkpoint digest"):
        m.main([*args, *U])
    assert not posts
    with pytest.raises(ValueError, match="read-only"):
        m.arguments([args[0], str(Path(args[0]) / "overwrite"), *args[2:]])


def test_blocked_goal_never_materializes_previous_pending(tmp_path, monkeypatch):
    first = "拿香蕉"
    args = source(
        tmp_path,
        monkeypatch,
        [[first, "Pick:香蕉"], ["执行了吗", "status:plan_only"]],
        [new(first), {"intent": "task_progress"}],
        None,
    )
    posts = model(monkeypatch, [])
    summary = m.main([*args, *U])
    assert summary["counts"] == {"inactive": 1} and not posts
    assert not (tmp_path / "effects/proofs").exists()


@pytest.mark.parametrize("bad", [503, {"invalid": True}])
def test_invalid_domain_answer_and_http_failure_remain_diagnostic(tmp_path, monkeypatch, bad):
    args = placement(tmp_path, monkeypatch)
    requests = model(monkeypatch, [bad, bad])
    result = m.main([*args, *U, "--turn", "private_case:2"])
    assert result["counts"] == {"partial": 1}
    assert len(requests) == (2 if bad == 503 else 1)
    assert not m.audit.lines(tmp_path / "effects/effects.jsonl")
    p = proof(tmp_path)
    assert not p["typed"]["accepted"] and not p["complete"]
    assert p["typed"]["requests"][0]["attempts"][0]["status"] != "succeeded"


def test_first_bad_answer_and_native_repair_are_cached_individually(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch)
    cache = tmp_path / "cache"
    wrong = original()
    wrong["o"][0]["ds"] = "s"
    posts = model(monkeypatch, [wrong, original()])
    flags = [*U, "--turn", "private_case:2", "--cache", str(cache)]
    result = m.main([*args, *flags])
    assert result["requests"] == {"http": 2, "hits": 2}
    assert result["counts"] == {"match": 1}
    assert len(posts) == 2
    retry = json.loads(posts[1]["messages"][-1]["content"])
    assert retry["previous_output"] == wrong
    assert set(retry) == {"instruction", "step_references", "previous_output", "validation_error"}
    assert retry["instruction"] == "把香蕉放到锅左边"
    a, b = proof(tmp_path)["typed"]["requests"][0]["attempts"]
    assert a["status"] != "succeeded" and b["status"] == "succeeded" and b["retry_index"] == 1
    offline = m.main([*repeat(args, "again"), *flags, "--cache-only"])
    assert offline["counts"] == result["counts"] and offline["requests"] == {"hits": 4}


def test_fixed_batch_uses_prior_from_other_run_and_writes_disjoint_sidecars(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch)
    batch = m.sibling("dialogue_v31_fixed")
    out = tmp_path / "fixed"
    requests = model(monkeypatch, [modify("改到右边", relation="right_of"), modify("间隔五厘米", distance="五厘米")])
    batch.main([str(tmp_path / "source.json"), str(out), "--prefix", args[0], *LOCAL])
    assert len(requests) == 2
    posts = model(monkeypatch, [original()])
    result = m.main([str(out), *args[1:], *U])
    assert len(posts) == 1 and result["counts"] == {"match": 2}
    for n in (2, 3):
        root = tmp_path / "effects" / f"turn-{n:02d}"
        (pointer,) = m.audit.lines(root / "effects.jsonl")
        p = m.read(root / pointer["path"])
        assert p["turn"] == n and p["typed_before"]["index"] == n - 1
        assert p["typed_before"]["input"]["root"] == args[0]
        assert m.sha(root / pointer["path"]) == pointer["sha256"]
    assert not (tmp_path / "effects/effects.jsonl").exists()


@pytest.mark.parametrize("label", ["PickandPlace:apple_A:inside:tray_A", "PickandPlace:苹果甲:inside:托盘"])
def test_fixture_ids_are_never_filled_from_answer(label, tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch, label=label)
    model(monkeypatch, [original()])
    result = m.main([*args, *U, "--turn", "private_case:2"])
    assert result["counts"] == {"partial": 1}
    assert not proof(tmp_path)["complete"]


@pytest.mark.parametrize(
    ("name", "expected", "attrs"),
    [
        ("metal_pot", "锅", set()),
        ("yellow_handled_spoon", "勺子", {"黄"}),
        ("红色积木", "积木", {"红"}),
        ("小熊", "小熊", set()),
        ("bear_toy", "小熊", set()),
        ("红勺", "勺子", {"红"}),
        ("上层抽屉", "抽屉", {"上层"}),
        ("rightmost", "", set()),
        ("unknown_banana", "", set()),
        ("apple_A", "", set()),
        ("香蕉和苹果", "", set()),
    ],
)
def test_descriptor_vocabulary_requires_full_typed_words(name, expected, attrs):
    assert m.noun(name) == (expected or None, attrs)


def test_missing_qualifier_cannot_be_supplied_by_gold_and_wrong_color_is_a_conflict():
    expected = m.audit.annotation("PickandPlace:绿袋:left_of:棕袋")
    raw = [
        {
            "action": "PickandPlace",
            "source": {"noun": "零食袋", "attrs": []},
            "destination": {"noun": "袋子", "attrs": ["棕"]},
            "relation": "left_of",
        }
    ]
    with pytest.raises(ValueError, match="unverified_descriptor"):
        m.project(raw, expected)
    raw[0]["source"]["attrs"] = ["蓝"]
    assert m.audit.operation_match(expected, m.project(raw, expected)) == "conflict"
    raw[0]["source"]["attrs"] = ["绿"]
    assert m.audit.operation_match(expected, m.project(raw, expected)) == "match"


def test_no_route_or_scene_authority_and_digest_required():
    pipe = m.RobotU(None)
    original_call = {"scene": None, "step_kind": "robot_task", "resolved_roles": {}}
    for params in ({"scene": object()}, {"step_kind": "scene_edit"}, {"resolved_roles": {"source": "bound"}}):
        with pytest.raises(RuntimeError):
            pipe.understand_turn("private", **{**original_call, **params})
    for args in ([*LOCAL], ["--url", "https://example.org/v1"], ["--cache-only"]):
        with pytest.raises(SystemExit):
            m.arguments(["a", "b", "--frozen", "f", *args])


@pytest.mark.parametrize("mode", ["dry", "direct", "partial"])
def test_audit_validates_coverage_proofs_cache_and_both_sides_without_http(tmp_path, monkeypatch, mode):
    args = placement(tmp_path, monkeypatch)
    posts = model(monkeypatch, [original()] if mode == "direct" else [{"invalid": True}])
    m.main(args if mode == "dry" else [*args, *U])
    before = len(posts)
    result = m.main(["--verify", args[1]])
    assert result["verified"] == 2 and len(posts) == before
    assert result["unique_completions"] == int(mode != "dry")
    if mode == "dry":
        return
    assert result["attempts"] == 4 and result["cache_hits"] == 3
    p = proof(tmp_path)
    request = p["typed_before"]["requests"][0]["attempts"][0]
    raw = Path(args[1]) / request["path"]
    raw.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Evidence changed"):
        m.main(["--verify", args[1]])
    assert len(posts) == before


@pytest.mark.parametrize("hidden", [True, False])
def test_ungrounded_open_is_unverified_even_when_u_guessed_the_fixture(tmp_path, monkeypatch, hidden):
    args = close_fixture(tmp_path, monkeypatch, hidden_open=hidden)
    answers = close_raw()
    for index, answer in enumerate(answers):
        opening = {"op": "open", "t": "d", "dp": []}
        if index:
            opening["si"] = "u1"
        answer["o"].insert(0, opening)
    model(monkeypatch, answers)
    result = m.main([*args, *U])
    assert result["counts"] == {"partial": 1}
    current = proof(tmp_path)["current"]
    assert current["raw_comparison"] == ("match" if hidden else "conflict")
    assert current["state"] == "partial" and current["without_open"] == "match"
    assert current["observed_open"] and not current["explicit_open"]
    assert not m.audit.lines(tmp_path / "effects/effects.jsonl")


def test_user_requested_separate_open_remains_observable(tmp_path, monkeypatch):
    args = source(
        tmp_path,
        monkeypatch,
        [["拿香蕉", "Pick:香蕉"], ["打开抽屉", "Open:抽屉"]],
        [new("拿香蕉"), new("打开抽屉")],
        None,
    )
    model(monkeypatch, [raw([("d", "drawer", "container", "抽屉")], [{"op": "open", "t": "d", "dp": []}])])
    result = m.main([*args, *U])
    assert result["counts"] == {"match": 1}
    assert proof(tmp_path)["operations"] == [{"action": "Open", "source": "抽屉"}]


def test_locked_rescore_never_opens_client_or_substitutes_other_cached_answers(tmp_path, monkeypatch):
    args = placement(tmp_path, monkeypatch)
    model(monkeypatch, [original()])
    first = m.main([*args, *U])

    def denied(*args, **kwargs):
        raise AssertionError("No client may be constructed")

    monkeypatch.setattr(httpx.Client, "__init__", denied)
    locked = [*repeat(args, "locked"), "--cache-only", "--lock-from", args[1]]
    result = m.main(locked)
    assert result["requests"] == {"hits": 4} and result["counts"] == first["counts"]
    assert m.verify(tmp_path / "locked")["cache_hits"] == 4
    with pytest.raises(SystemExit):
        m.arguments([*locked, *U])
    with pytest.raises(SystemExit):
        m.arguments([*repeat(args, "wrong"), "--lock-from", args[1]])
    settings = m.arguments(locked)
    cache = m.Cache(None, settings.cache, settings.model_sha256, settings.locked)
    first_wire, receipt = settings.locked[0]
    entry = m.read(Path(receipt["path"]))
    assert m.digest(entry["input"]) == first_wire
    body = {**entry["input"]["request"], "temperature": 0.2}
    changed = {**entry["input"], "request": body}
    m.write(settings.cache / (m.digest(changed) + ".json"), {**entry, "input": changed})
    with pytest.raises(RuntimeError, match="differs from locked"):
        cache.post(entry["input"]["url"], headers={"X-Request-ID": "new"}, json=body, timeout=10)
