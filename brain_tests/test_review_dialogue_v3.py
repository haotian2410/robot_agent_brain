"""Pure offline tests of the independent paired audit, without model or service imports."""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOL = Path(__file__).resolve().parents[1] / "scripts/fusion/review_dialogue_v3.py"
audit = SimpleNamespace(**runpy.run_path(str(TOOL)))


@pytest.mark.parametrize(
    "label,text,family,reason",
    [
        (
            "PickandPlace:刷子:front_of:毛巾:5cm",
            "Place the brush in front of the towel, leaving 50 millimeters.",
            "B",
            "placement_constraints",
        ),
        (
            "PickandPlace:刷子:front_of:毛巾:5cm",
            "Place the brush behind the towel, leaving 50 millimeters.",
            "B",
            "contradictory_direction",
        ),
        ("PickandPlace:香蕉:right_of:锅:5cm", "把香蕉放到锅右边，留五十毫米", "B", "placement_constraints"),
        ("PickandPlace:香蕉:right_of:锅:5cm", "把香蕉放到锅右边，留五厘米或十厘米", "B", "wrong_or_lost_distance"),
        ("PickandPlace:香蕉:right_of:锅", "把香蕉放到锅右边，留两厘米", "B", "wrong_or_lost_distance"),
        ("Open:抽屉,PickandPlace:香蕉:inside:抽屉", "把香蕉放进抽屉，保持打开", "C", "placement_constraints"),
        (
            "PickandPlace:香蕉:inside:抽屉",
            "Put the banana into the drawer, then close it, but leave it open.",
            "C",
            "close_retained",
        ),
        (
            "PickandPlace:香蕉:inside:抽屉",
            "Put the banana in the drawer. Don't close it.",
            "C",
            "placement_constraints",
        ),
        ("PickandPlace:香蕉:inside:抽屉,Close:抽屉", "关上抽屉；把香蕉放进抽屉", "C", "close_order_or_duplicate"),
        ("PickandPlace:香蕉:inside:抽屉,Close:抽屉", "把香蕉放进抽屉，最后不要关", "C", "close_missing_or_vetoed"),
        (
            "PickandPlace:香蕉:front_of:锅,PickandPlace:铲子:inside:锅",
            "把香蕉移到锅前面，然后把锅左边的铲子放到锅里",
            "D",
            "placement_constraints",
        ),
        (
            "PickandPlace:面包:on:黄布,PickandPlace:勺子:inside:锅",
            "再把面包放到黄布上；然后先把勺子放进锅里",
            "D",
            "first_marker_on_second_clause",
        ),
        ("PickandPlace:杯子:behind:毛巾:3cm", "把杯子放到毛巾后面", None, "wrong_or_lost_distance"),
        (
            "~PickandPlace:叉子:inside:抽屉,PickandPlace:勺子:inside:抽屉",
            "把桌上的另外两样餐具收进抽屉",
            None,
            "unspecified_exclusion_set",
        ),
        (
            "~PickandPlace:apple_A:inside:tray_A,PickandPlace:banana_A:inside:tray_A",
            "把桌上所有水果放进托盘",
            None,
            "collective_membership",
        ),
        (
            "~PickandPlace:apple_A:inside:tray_A,PickandPlace:apple_B:inside:tray_A",
            "把右边的苹果放进托盘；然后把两个苹果都放进托盘",
            None,
            "previous_one_plus_whole_group",
        ),
    ],
)
def test_effective_language_constraints(label, text, family, reason):
    assert audit.text_reading(text, label, "", "fixture:f008", family).reason == reason


@pytest.mark.parametrize(
    "first,reason",
    [
        ("Put the clear water bottle to the right of the green bag", "placement_constraints"),
        ("Put the clear water bottle to the right of the red can", "changed_anchor"),
        ("Put the clear water bottle to its right", "first_anchor_has_no_antecedent"),
        ("the clear water bottle to the right of the green bag", "first_predicate_elided_after_swap"),
    ],
)
def test_an_anchor_in_the_second_clause_does_not_license_the_first(first, reason):
    label = "PickandPlace:水瓶:right_of:绿袋,PickandPlace:红罐:left_of:绿袋"
    text = first + "; then put the red can to the left of the green bag."
    assert audit.text_reading(text, label, "", None, "D").reason == reason


def test_container_of_close_is_independent_of_placement():
    label = "PickandPlace:香蕉:inside:抽屉,Close:抽屉"
    text = "把香蕉放进抽屉，然后关上柜子"
    assert audit.text_reading(text, label, "", None, "C").reason == "closing_wrong_container"
    assert (
        audit.text_reading("Put the banana in the drawer, then close it.", label, "", None, "C").kind == "text_evidence"
    )


def revision(field, value, prior, *, user, expected):
    previous = {
        "pending": [{"key": f"p{n}", "instruction": text, "route": "robot_task"} for n, text in enumerate(prior, 1)],
        "original_expected": "",
    }
    order = value if field == "step_order" else list(range(1, len(prior)))
    compiled = [{"origin": "pending", "inherited_from": f"p{n}", "instruction": prior[n - 1]} for n in order]
    saved = [dict(previous["pending"][old - 1], key=f"p{n}") for n, old in enumerate(order, 1)]
    if field == "withdraw_last":
        for p in saved:
            p["prohibitions"] = ["close"]
    turn = {
        "user": user,
        "original_expected": expected,
        "intent": "revise",
        "language_reply": None,
        "effective": "；".join(audit.instructions(saved)),
        "pending": saved,
        "before": {"remaining_steps": prior, "references": {}},
        "cd": {"decision": {"change": {"field": field, "value": value, "quote": user}}, "steps": compiled},
    }
    return turn, previous


def test_verified_withdrawal_requires_saved_veto_and_carried_keys():
    turn, prev = revision(
        "withdraw_last",
        "close",
        ["把香蕉放进抽屉", "最后关好"],
        user="不要关了",
        expected="PickandPlace:香蕉:inside:抽屉",
    )
    assert audit.trace_reading(turn, prev)["state"] == "verified"
    del turn["pending"][0]["prohibitions"]
    turn["cd"]["steps"][0]["inherited_from"] = "p2"
    result = audit.trace_reading(turn, prev)
    assert result["state"] == "unverified"
    assert set(result["issues"]) == {"withdrawal_veto_missing", "carried_keys_differ"}


def test_checked_permutation_is_separate_from_semantic_order():
    turn, prev = revision(
        "step_order",
        [2, 1],
        ["把香蕉和西兰花放进抽屉", "最后关好"],
        user="两个食材的顺序反过来",
        expected="PickandPlace:西兰花:inside:抽屉,PickandPlace:香蕉:inside:抽屉,Close:抽屉",
    )
    assert audit.trace_reading(turn, prev)["state"] == "verified"
    observed = audit.read_effect(turn, prev, photo=None, options={}, family=None)
    assert observed.kind == "wrong_edit"
    assert observed.reason == "close_order_or_duplicate"


def test_identity_is_not_an_accepted_withdrawal():
    turn, prev = revision(
        "step_order",
        [1, 2],
        ["把右边的瓶子放到托盘里", "把左边的瓶子放到托盘里"],
        user="左边那瓶不要了",
        expected="PickandPlace:右瓶:inside:托盘",
    )
    prev["original_expected"] = turn["original_expected"] + ",PickandPlace:左瓶:inside:托盘"
    assert audit.trace_reading(turn, prev)["state"] == "identity"
    assert audit.read_effect(turn, prev, photo=None, options={}, family=None).reason == "withdrawn_source_retained"


def order_case(tmp_path, old=None, new=None, join="；然后"):
    """Write a minimal independent request transcript for two reversible steps."""
    old = old or ["先把苹果放进碗", "再把香蕉放到锅右边"]
    new = new or ["把香蕉放到锅右边", "把苹果放进碗"]
    turn, prev = revision(
        "step_order",
        [2, 1],
        old,
        user="把这两步互换。",
        expected="PickandPlace:香蕉:right_of:锅,PickandPlace:苹果:inside:碗",
    )
    prev["pending"][1]["roles"] = {"source": "fruit", "reference": "vessel"}
    turn["pending"][0]["roles"] = prev["pending"][1]["roles"].copy()
    for i, (saved, compiled, text) in enumerate(zip(turn["pending"], turn["cd"]["steps"], new, strict=True), 1):
        saved["instruction"] = text
        compiled.update(step=i, source_text=compiled["inherited_from"], references=[], instruction=text)
    cd = turn["cd"]
    cd["decision"].update(intent="revise", steps=[])
    cd["segments"] = [{"route": "robot_task", "instructions": new, "bindings": {}}]
    turn["before"]["revise_segment_length"] = 2
    request_id = "c" * 32
    turn.update(
        effective=join.join(new),
        current_goal=join.join(new),
        remaining=[join.join(new)],
        calls=[{"stage": "context_decomposition", "status": "succeeded", "request_id": request_id}],
    )
    payload = {"current_input": turn["user"], "memory": turn["before"], "available_changes": {"step_order": "array"}}
    props = {
        "field": {"enum": ["step_order"]},
        "quote": {"enum": [turn["user"]]},
        "value": {
            "type": "array",
            "minItems": 2,
            "maxItems": 2,
            "uniqueItems": True,
            "items": {"type": "integer", "minimum": 1, "maximum": 2},
        },
    }
    revision_branch = {"intent": {"enum": ["revise"]}, "change": {"anyOf": [{"properties": props}]}}
    record = {
        "call": turn["calls"][-1],
        "request": {
            "messages": [{"role": "user", "content": json.dumps(payload)}],
            "response_format": {"json_schema": {"schema": {"anyOf": [{"properties": revision_branch}]}}},
        },
        "response": json.dumps({"intent": "revise", "change": cd["decision"]["change"]}),
    }
    path = tmp_path / "diagnostics" / "context_decomposition" / (request_id + ".json")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return turn, prev, path


def test_calibration_retains_original_and_requires_authenticated_order_trace(tmp_path):
    turn, prev, path = order_case(tmp_path)
    assert audit.trace_reading(turn, prev)["issues"] == ["changed_unrequested_text"]
    record = {
        "v3": {"effective": turn["effective"], "reply": None, "intent": "revise", "assessment": "review"},
        "options": {},
    }
    current = audit.reviewed(turn, prev, record, None, "D", "v3", run=tmp_path)
    assert current["original"]["assessment"] == "review"
    assert current["uncalibrated"] == {"kind": "trace_conflict", "reason": "changed_unrequested_text"}
    assert current["kind"] == "text_evidence"
    proof = current["trace"]["connector_calibration"]
    assert proof["source_keys"] == ["p2", "p1"]
    assert proof["permission"]["sha256"] == audit.digest(path)
    assert [p["before"] for p in proof["edits"]] == ["再", "先"]
    row = {"v2": {"kind": "text_evidence"}, "v3": current}
    assert audit.pair_counts([row], uncalibrated=True)["v3"] == 0
    assert audit.pair_counts([row])["v3"] == 1
    # A structurally lawful swap still fails when the requested ordering is different.
    turn["original_expected"] = "PickandPlace:苹果:inside:碗,PickandPlace:香蕉:right_of:锅"
    wrong = audit.reviewed(turn, prev, record, None, "D", "v3", run=tmp_path)
    assert wrong["kind"] == wrong["uncalibrated"]["kind"] == "wrong_edit"


@pytest.mark.parametrize(
    "old,new,join",
    [
        (["先把钢笔收起", "然后把书合上"], ["先把书合上", "再把钢笔收起"], "；"),
        (["First, take the note", "then fold the paper"], ["fold the paper", "take the note"], "; then "),
        (["先将盒子推开", "最后将书拿走"], ["将书拿走", "将盒子推开"], "；然后"),
    ],
)
def test_initial_order_connectives_only(tmp_path, old, new, join):
    turn, prev, _ = order_case(tmp_path, old, new, join)
    trace = audit.trace_reading(turn, prev, run=tmp_path)
    assert trace["state"] == "verified" and trace["connector_calibration"]


@pytest.mark.parametrize(
    "source,rewrite",
    [
        ("再把信件移到盒子左侧", "把信件移到盒子右侧"),
        ("然后把盒子放到盘子上", "把盘子放到盒子上"),
        ("再把红球放到盘子上", "把绿球放到盘子上"),
        ("然后把两个信封收到抽屉", "把一个信封收到抽屉"),
        ("再把书移到笔旁五厘米", "把书移到笔旁"),
        ("随后把书放下，不关门", "把书放下，关门"),
        ("再把盘子拿起一次", "把盘子拿起"),
        ("最后一个盒子不要动", "一个盒子不要动"),
        ("再移动十厘米", "移动十厘米"),
        ("把最后一个纸盒移走", "把纸盒移走"),
        ("last cup goes on the rack", "cup goes on the rack"),
        ("then fold the paper", "Fold the paper"),
        ("then take the second box", "take the box"),
    ],
)
def test_order_does_not_license_editing_the_command(tmp_path, source, rewrite):
    turn, prev, _ = order_case(tmp_path, ["先把书打开", source], [rewrite, "把书打开"])
    trace = audit.trace_reading(turn, prev, run=tmp_path)
    assert trace["state"] == "unverified" and "changed_unrequested_text" in trace["issues"]


@pytest.mark.parametrize(
    "mutation",
    [
        "no_file",
        "raw_menu",
        "schema_width",
        "response_order",
        "request_memory",
        "compiled_source",
        "producer",
        "compiled_role",
        "saved_role",
        "lost_condition",
        "pending_key",
        "extra_task",
        "partial_width",
        "missing_intent",
        "dependency",
        "wrong_origin",
        "wrong_effect",
        "wrong_segment",
        "status",
        "quote",
        "identity",
    ],
)
def test_full_order_authority_and_key_role_equivalence_are_mandatory(tmp_path, mutation):
    turn, prev, path = order_case(tmp_path)
    record = json.loads(path.read_text(encoding="utf-8"))
    message = record["request"]["messages"][0]
    payload = json.loads(message["content"])
    if mutation == "raw_menu":
        payload["available_changes"] = {}
    elif mutation == "request_memory":
        payload["memory"]["remaining_steps"].reverse()
    elif mutation == "schema_width":
        props = record["request"]["response_format"]["json_schema"]["schema"]["anyOf"][0]["properties"]
        props["change"]["anyOf"][0]["properties"]["value"]["maxItems"] = 3
    elif mutation == "response_order":
        raw = json.loads(record["response"])
        raw["change"]["value"] = [1, 2]
        record["response"] = json.dumps(raw)
    elif mutation == "compiled_source":
        turn["cd"]["steps"][0]["source_text"] = "p1"
    elif mutation == "producer":
        turn["cd"]["steps"][0]["inherited_from"] = "p1"
    elif mutation == "compiled_role":
        turn["cd"]["steps"][0]["references"] = [{"role": "target", "ref": "step_1.result"}]
    elif mutation == "saved_role":
        turn["pending"][0]["roles"]["reference"] = "other"
    elif mutation == "lost_condition":
        prev["pending"][1]["conditions"] = {"side": "left"}
    elif mutation == "pending_key":
        turn["pending"][1]["key"] = "p7"
    elif mutation == "extra_task":
        turn["cd"]["decision"]["steps"] = [{"step": 1, "instruction": "do more"}]
    elif mutation == "partial_width":
        turn["before"]["revise_segment_length"] = 1
    elif mutation == "missing_intent":
        turn["cd"]["decision"]["intent"] = "continue"
    elif mutation == "dependency":
        prev["pending"][1]["depends_on"] = {"target": "p1"}
    elif mutation == "wrong_origin":
        turn["cd"]["steps"][0]["origin"] = "current"
    elif mutation == "wrong_effect":
        turn["effective"] = turn["current_goal"] = turn["effective"] + "；再关门"
        turn["remaining"] = [turn["effective"]]
    elif mutation == "wrong_segment":
        turn["cd"]["segments"][0]["instructions"].append("extra")
    elif mutation == "status":
        turn["calls"][0]["status"] = "failed"
    elif mutation == "quote":
        turn["cd"]["decision"]["change"]["quote"] = "not in input"
    elif mutation == "identity":
        turn["cd"]["decision"]["change"]["value"] = [1, 2]
    if mutation == "no_file":
        path.unlink()
    else:
        message["content"] = json.dumps(payload)
        path.write_text(json.dumps(record), encoding="utf-8")
    trace = audit.trace_reading(turn, prev, run=tmp_path)
    assert "connector_calibration" not in trace
    assert "changed_unrequested_text" in trace["issues"]


def test_reference_guard_preserves_prior_and_gets_no_credit_even_if_candidate_is_correct():
    prev = {"pending": [{"key": "p1", "instruction": "把黄瓜放进抽屉"}]}
    turn = {
        "pending": prev["pending"],
        "effective": None,
        "user": "Close it.",
        "language_reply": "Which object?",
        "original_expected": "PickandPlace:黄瓜:inside:抽屉,Close:抽屉",
        "intent": "append",
        "service_error": {"code": "context_reference_stale"},
        "cd": {"decision": {"steps": [{"step": 1, "instruction": "Close the drawer.", "inherited_from": "pending.1"}]}},
    }
    trace = audit.trace_reading(turn, prev)
    assert trace["retained_prior"] and trace["proposal_only"] == ["Close the drawer."]
    assert trace["references"] is None
    assert audit.read_effect(turn, prev, photo=None, options={}, family="C").kind == "reference_guard"
    turn["original_expected"] = "needs_clarification"
    assert (
        audit.read_effect(turn, prev, photo=None, options={"photo": "new"}, family=None).kind == "guard_clarification"
    )


def test_projected_symbolic_edges_are_checked_after_prefix_merge():
    turn = {
        "effective": "放苹果；放香蕉；关门",
        "pending": [
            {"key": "p1", "instruction": "放苹果"},
            {"key": "p2", "instruction": "放香蕉"},
            {"key": "p3", "instruction": "关门", "depends_on": {"target": "p2"}},
        ],
        "cd": {
            "steps": [
                {"instruction": word, "origin": origin}
                for word, origin in [("放苹果", "pending"), ("放香蕉", "current"), ("关门", "current")]
            ],
            "decision": {
                "steps": [{"step": 1}, {"step": 2, "references": [{"role": "target", "ref": "step_1.result"}]}]
            },
        },
    }
    assert not audit.trace_reading(turn, {})["issues"]
    turn["pending"][2]["depends_on"] = {"target": "p1"}
    assert audit.trace_reading(turn, {})["issues"] == ["saved_local_edge_differs"]


def test_clarification_comes_from_the_service_not_the_fixture():
    turn = {
        "original_expected": "needs_clarification",
        "user": "那个",
        "effective": "那个",
        "intent": "new_task",
        "fixture_disposition": "clarification_required",
        "lifecycle": "waiting",
    }
    assert (
        audit.read_effect(turn, {"intent": "cancel"}, photo=None, options={}, family=None).kind == "deferred_question"
    )
    turn.update(effective=None, intent="ask", error={"code": "context_action_ambiguous"}, language_reply="哪一个？")
    assert audit.read_effect(turn, {}, photo=None, options={}, family=None).kind == "expected_clarification"
    turn.update(language_reply="已记录。")
    assert audit.read_effect(turn, {}, photo=None, options={}, family=None).kind == "manual"


def test_status_and_cancel_require_observed_outcomes():
    prev = {"goal_id": 1, "current_goal": "put cup into tray"}
    turn = dict(
        prev,
        user="Done yet?",
        intent="status",
        original_expected="status:plan_only",
        effective=None,
        language_reply="The plan is ready. It has not been executed.",
    )
    assert audit.read_effect(turn, prev, photo=None, options={}, family="status").kind == "control_evidence"
    turn["goal_id"] = 2
    assert audit.read_effect(turn, prev, photo=None, options={}, family="status").kind == "wrong_edit"
    turn.update(
        intent="cancel",
        user="Cancel it.",
        original_expected="cancelled",
        language_reply="Cancelled.",
        lifecycle="cancelled",
        pending=[],
        current_goal="",
    )
    assert audit.read_effect(turn, prev, photo=None, options={}, family="cancelled").kind == "control_evidence"
    turn["pending"] = [{"instruction": "still active"}]
    assert audit.read_effect(turn, prev, photo=None, options={}, family="cancelled").kind == "wrong_edit"


def test_intersection_does_not_drop_guarded_turns_or_compare_different_inputs():
    def sample(n, kind):
        return {
            "case": "continuity-B01",
            "turn": n,
            "family": "B",
            "v2": {"kind": "text_evidence"},
            "v3": {"kind": kind, "reason": kind},
        }

    a = [sample(2, "text_evidence"), sample(3, "text_evidence")]
    b = [sample(3, "reference_guard"), sample(4, "invalid")]
    report = audit.comparison({"first": (None, a, None), "later": (None, b, None)})
    assert "| later | 1 | 1 | 0 | — | continuity-B01:3 |" in report
    assert "continuity-B01:2" not in report and "continuity-B01:4" not in report


def test_unsaved_or_missing_prior_edge_is_visible():
    prior = {
        "pending": [
            {"key": "p1", "instruction": "放香蕉"},
            {"key": "p2", "instruction": "再放苹果", "depends_on": {"destination": "p1"}},
        ]
    }
    turn = {
        "effective": "放香蕉；再放苹果；关门",
        "pending": [{"key": f"p{i}", "instruction": word} for i, word in enumerate(("放香蕉", "再放苹果", "关门"), 1)],
        "cd": {
            "steps": [
                {"origin": "pending", "inherited_from": "p1", "instruction": "放香蕉"},
                {"origin": "pending", "inherited_from": "p2", "instruction": "再放苹果"},
                {"origin": "current", "instruction": "关门"},
            ]
        },
    }
    assert audit.trace_reading(turn, prior)["issues"] == ["lost_inherited_edge"]
    turn["pending"][1]["depends_on"] = {"destination": "p1"}
    assert audit.trace_reading(turn, prior)["issues"] == []


def test_trace_keys_integrity_and_immutable_output(tmp_path):
    """A one-turn run with no joined V2 grades must still use the actual V2 transcript."""
    inputs, baseline, run, out = [tmp_path / name for name in ("inputs", "baseline", "run", "review")]
    for folder in (inputs, baseline, run):
        folder.mkdir()

    def store(path, data):
        path.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")

    name = "continuity-C99"
    label = "PickandPlace:香蕉:inside:抽屉"
    turn, prev = revision("withdraw_last", "close", ["把香蕉放进抽屉", "最后关好"], user="不要关了", expected=label)
    prev.update(index=1, user="放香蕉再关抽屉", original_expected=label + ",Close:抽屉")
    turn.update(index=2)
    source = inputs / "semantic.json"
    store(source, [{"id": name, "photo": "C99", "turns": [[t["user"], t["original_expected"]] for t in (prev, turn)]}])
    store(
        run / "scope.json",
        {
            "source_sha256": audit.digest(source),
            "through": 2,
            "language_goals": [name],
            "selected": {"cases": 1, "transitions": 1},
        },
    )
    store(run / "prompts.jsonl", {"case": name, "previous": prev, "turns": [turn]})
    store(baseline / "prompts.jsonl", {"case": name, "turns": [prev, {k: v for k, v in turn.items() if k != "cd"}]})
    row = {
        "case": name,
        "turn": 2,
        "group": "C",
        "user": turn["user"],
        "original_expected": label,
        "previous": prev["user"],
        "options": {},
    }
    store(
        baseline / "language_check.json",
        [dict(row, result="ok", intent="revise", target=turn["effective"], reply=None)],
    )
    row["v3"] = {
        "assessment": "review",
        "mark": "ok",
        "attempts": [],
        "effective": turn["effective"],
        "intent": "revise",
        "reply": None,
    }
    store(run / "language_check.json", [row])
    hashes = {p: audit.digest(p) for p in tmp_path.glob("*/*")}
    audit.write_review([run], source, baseline, out)
    info = audit.read_json(out / "run" / "summary.json")
    assert info["same_input"]["total"]["both"] == 1
    assert info["reviewed_as_evidence"]["v3"] == [name + ":2"]
    assert info["original"]["v3_assessment"] == {"review": 1}
    assert all(audit.digest(p) == before for p, before in hashes.items())
    with pytest.raises(FileExistsError):
        audit.write_review([run], source, baseline, out)
    with pytest.raises(ValueError, match="outside"):
        audit.write_review([run], source, baseline, run / "new")
    store(run / "language_check.json", [row, row])
    with pytest.raises(ValueError, match="Duplicate"):
        audit.write_review([run], source, baseline, out.parent / "invalid")
    assert not (out.parent / "invalid").exists()
