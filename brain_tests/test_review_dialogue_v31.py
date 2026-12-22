"""Independent read-only audit of the ordered dialogue protocol. No simulation or model imports."""

from __future__ import annotations

import json
import runpy
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOL = Path(__file__).resolve().parents[1] / "scripts/fusion/review_dialogue_v31.py"
audit = SimpleNamespace(**runpy.run_path(str(TOOL)))


def step(alias, text, **fields):
    return {
        "key": "stable-" + alias,
        "id": alias,
        "route": "robot_task",
        "instruction": text,
        "roles": {},
        "conditions": {},
        **fields,
    }


def dialogue(prior, final, request, before, after, family, user, *, removed=None, intent="update"):
    group = "synthetic"
    decision = {"intent": intent, "steps": request, "removed": removed or [], "quote": user}
    previous = {
        "index": 1,
        "user": "first",
        "original_expected": before,
        "goal_id": "goal",
        "effective": "；".join(s["instruction"] for s in prior),
        "intent": "new_task",
        "pending": deepcopy(prior),
        "current_goal": "my plan",
    }
    current = {
        "index": 2,
        "user": user,
        "original_expected": after,
        "intent": intent,
        "goal_id": "goal",
        "effective": "；".join(s["instruction"] for s in final) or None,
        "language_reply": None,
        "error": None,
        "cd": {"protocol": audit.PROTOCOL, "decision": decision},
        "queued": [],
        "ordered": {
            "prior": deepcopy(prior),
            "final": deepcopy(final),
            "removed": deepcopy(removed or []),
            "activated": True,
        },
        "pending": deepcopy(final),
    }
    row = {
        "case": group,
        "turn": 2,
        "user": user,
        "family": family,
        "photo": "fixture",
        "original_expected": after,
        "expected": audit.annotation(after),
        "prior_label": before,
        "options": {"task_link": "same"},
    }
    return row, current, previous


def swap(connectors=False):
    left = step("p1", "先把香蕉放到锅左边" if connectors else "把香蕉放到锅左边")
    right = step("p2", "再把苹果放到锅右边" if connectors else "把苹果放到锅右边")
    labels = ["PickandPlace:香蕉:left_of:锅", "PickandPlace:苹果:right_of:锅"]
    return dialogue(
        [left, right],
        [right, left],
        [{"id": "p2"}, {"id": "p1"}],
        ",".join(labels),
        ",".join(reversed(labels)),
        "D",
        "Reverse their order",
    )


def measurement():
    prior = step("p1", "把苹果放到锅右边")
    update = dict(prior, conditions={"destination.distance": "50 mm"})
    user = "leave 50 mm"
    change = {"id": "p1", "edit": {"destination": {"distance": "50 mm"}}, "quote": user}
    label = "PickandPlace:苹果:right_of:锅"
    return dialogue([prior], [update], [change], label, label + ":5cm", "B", user)


def close(adding=True):
    move = step("p1", "把苹果放进抽屉")
    closing = step("n1" if adding else "p2", "关上抽屉")
    after = "PickandPlace:苹果:inside:抽屉"
    before = after + ",Close:抽屉"
    if adding:
        return dialogue(
            [move], [move, closing], [{"id": "p1"}, {"id": "n1", "quote": "关上抽屉"}], after, before, "C", "关上抽屉"
        )
    return dialogue(
        [move, closing],
        [move],
        [{"id": "p1"}],
        before,
        after,
        "C",
        "保持打开",
        removed=[{"id": "p2", "quote": "保持打开"}],
    )


def assess(data, proof=None, root=None):
    return audit.assess(*data, proof, root or Path("."))


def test_frozen_cohort_does_not_depend_on_observed_success(tmp_path):
    source = tmp_path / "cases.json"
    source.write_text(
        json.dumps(
            [
                {"id": "first", "photo": "p", "turns": [["a", "Pick:cup"], ["b", "cancelled"]]},
                {"id": "continuity-EN-D55", "photo": "p", "turns": [["a", "Pick:cup"], ["b", "Pick:cup"]]},
                {"id": "manual", "photo": "p", "turns": [["a", "Pick:cup"], ["b", "Pick:cup", {"photo": "next"}]]},
                {
                    "id": "real",
                    "photo": "p",
                    "turns": [["a", "Pick:cup"], ["@submit", "waiting_control"], ["@result", "met"]],
                },
            ]
        )
    )
    selected, excluded, rows = audit.cohort(source)
    assert len(selected) == 3
    assert [r["family"] for r in rows] == ["cancelled", "D", None]
    assert rows[-1]["photo"] == "next"
    assert excluded[0]["callbacks"] == [{"turn": 2, "event": "@submit"}, {"turn": 3, "event": "@result"}]


def test_prior_action_identities_define_order():
    result = assess(swap())
    assert result["ordered"]["expected_order"] == ["stable-p2", "stable-p1"]
    assert result["ordered"]["observed_delta"] == "source_permutation"
    assert result["ordered"]["order"] == "literal"
    assert result["state"] == "ordered_identity"
    assert result["fixed145"] is True
    assert "domain_effect_unverified" in result["flags"]


def test_explicit_array_wins_over_stale_connector_without_rewriting_old_score():
    result = assess(swap(True))
    assert result["state"] == "ordered_identity"
    assert result["language"]["reason"] == "first_marker_on_second_clause"
    assert not result["fixed145"]


def test_pure_slot_prefix_is_the_only_calibratable_nonliteral_swap():
    data = swap(True)
    _, current, _ = data
    for seq in (current["pending"], current["ordered"]["final"]):
        for s in seq:
            s["instruction"] = s["instruction"][1:]
    current["effective"] = "；".join(s["instruction"] for s in current["pending"])
    result = assess(data)
    assert result["ordered"]["order"] == "connector_equivalent"
    assert result["fixed145"] is True


@pytest.mark.parametrize(
    "field,value",
    [
        ("roles", {"destination": {"ids": [8]}}),
        ("conditions", {"source.count": "all"}),
        ("prohibitions", ["close"]),
        ("route", "scene_edit"),
        ("instruction", "把苹果放到锅左边"),
        ("bindings", {"source": [7]}),
        ("grants", {"source": {"ids": [1]}}),
        ("canonical", {"operation": "Pick"}),
        ("origin", {"groups": {"source": {"selected_ids": [5]}}}),
        ("origin", {"result_roles": {"source": "focus"}}),
        ("origin", {"changes": {"source": {"color": "red"}}}),
    ],
)
def test_connector_calibration_never_hides_other_changes(field, value):
    data = swap(True)
    turn = data[1]
    for seq in (turn["pending"], turn["ordered"]["final"]):
        seq[0]["instruction"] = seq[0]["instruction"][1:]
        seq[0][field] = value
    result = assess(data)
    assert result["state"] == "conflict"
    assert not result["fixed145"]


@pytest.mark.parametrize(
    "fault,code",
    [
        ("duplicate", "duplicate_id"),
        ("key", "duplicate_key"),
        ("dropped", "prior_partition"),
        ("pending", "persisted_final_differs"),
        ("previous", "prior_plan_differs"),
        ("wrong_order", "wrong_effective_order"),
        ("declared_order", "declared_order_not_activated"),
        ("completed", "completed_step_replayed"),
        ("withdraw_and_keep", "prior_partition"),
        ("dependency", "forward_or_lost_dependency"),
        ("change_goal", "update_changed_goal"),
        ("identity", "reused_step_redefined"),
    ],
)
def test_correct_surface_text_cannot_override_ledger_conflict(fault, code):
    row, t, p = swap()
    ordered = t["ordered"]
    final = ordered["final"]
    decision = t["cd"]["decision"]
    if fault == "duplicate":
        final[0]["id"] = "p1"
    if fault == "key":
        final[0]["key"] = "stable-p1"
    if fault == "dropped":
        final.pop()
        decision["steps"].pop()
    if fault == "pending":
        t["pending"].reverse()
    if fault == "previous":
        p["pending"][1]["roles"] = {"source": {"ids": [99]}}
    if fault == "wrong_order":
        final.reverse()
        decision["steps"].reverse()
    if fault == "declared_order":
        decision["steps"].reverse()
    if fault == "completed":
        ordered["completed"] = ["stable-p2"]
    if fault == "withdraw_and_keep":
        decision["removed"] = ordered["removed"] = [{"id": "p1", "quote": t["user"]}]
    if fault == "dependency":
        final[0]["depends_on"] = {"source": "stable-p1"}
    if fault == "change_goal":
        t["goal_id"] = "another"
    if fault == "identity":
        final[0]["key"] = "unrelated"
    if fault != "pending":
        t["pending"] = deepcopy(final)
    result = assess((row, t, p))
    assert result["language"]["kind"] == "text_evidence"
    assert result["state"] == "conflict"
    assert code in result["ordered"]["issues"]
    assert not result["fixed145"]


@pytest.mark.parametrize(
    "fault", ["not_activated", "bad_quote", "missing_prior", "missing_roles", "no_cd", "no_structure"]
)
def test_incomplete_proof_is_never_positive(fault):
    row, t, p = swap()
    if fault == "not_activated":
        t["ordered"]["activated"] = False
    if fault == "bad_quote":
        t["cd"]["decision"]["quote"] = "invented"
    if fault == "missing_prior":
        t["ordered"].pop("prior")
    if fault == "missing_roles":
        t["ordered"]["final"][1].pop("roles")
    if fault == "no_cd":
        t["cd"] = None
    if fault == "no_structure":
        t.pop("ordered")
    result = assess((row, t, p))
    assert result["state"] in {"insufficient", "invalid"}
    assert not result["fixed145"]


def test_unseparable_previous_text_is_not_a_role_mapping():
    data = swap()
    for seq in (data[1]["ordered"]["prior"], data[1]["ordered"]["final"], data[1]["pending"], data[2]["pending"]):
        for s in seq:
            s["instruction"] = "move it there"
    assert "prior_action_mapping_unclear" in assess(data)["flags"]


def test_literal_measurement_is_stored_but_needs_typed_effect():
    data = measurement()
    data[1]["effective"] += "，间隔5厘米"
    result = assess(data)
    assert result["ordered"]["observed_delta"] == "stored_slots_match"
    assert result["language"]["kind"] == "text_evidence"
    assert not result["fixed145"]
    assert result["state"] == "insufficient"
    assert "edit_needs_typed_effect" in result["flags"]


@pytest.mark.parametrize("altered", ["extra_slot", "wrong_value", "missing_value", "wrong_slot", "wrong_quote"])
def test_edit_scope_and_actual_storage(altered):
    data = measurement()
    t = data[1]
    patch = t["cd"]["decision"]["steps"][0]
    kept = t["ordered"]["final"][0]
    if altered == "extra_slot":
        kept["conditions"]["destination.relation"] = "left_of"
    if altered == "wrong_value":
        kept["conditions"]["destination.distance"] = "40 mm"
    if altered == "missing_value":
        kept["conditions"] = {}
    if altered == "wrong_slot":
        patch["edit"] = {"source": {"distance": "50 mm"}}
    if altered == "wrong_quote":
        patch["quote"] = "leave"
    t["pending"] = [deepcopy(kept)]
    result = assess(data)
    assert result["state"] == ("insufficient" if altered == "missing_value" else "conflict")
    assert result["ordered"].get("observed_delta") is None


@pytest.mark.parametrize("adding", [True, False])
def test_close_scope_is_observed_without_faking_scene_open(adding):
    data = close(adding)
    result = assess(data)
    assert result["state"] == "calibrated_language"
    assert result["fixed145"]
    assert result["ordered"]["observed_delta"] == ("append_final_step" if adding else "withdraw_final_step")
    assert "domain_effect_unverified" in result["flags"]


def test_single_text_matching_close_does_not_certify_a_different_final_plan():
    data = close(True)
    t = data[1]
    for seq in [t["ordered"]["final"], t["pending"]]:
        seq[-1]["instruction"] = "关上柜子"
    t["cd"]["decision"]["steps"][-1]["instruction"] = "关上柜子"
    result = assess(data)
    assert result["language"]["kind"] == "text_evidence"
    assert result["state"] == "conflict"
    assert not result["fixed145"]


def export_effect(data, root, ops, source="typed_u", complete=True, confirmed=True):
    row, t, _ = data
    proof = {
        "source": source,
        "goal_id": t["goal_id"],
        "turn": 2,
        "case": row["case"],
        "operations": ops,
        "complete": complete,
        "confirmed": confirmed,
    }
    path = root / "evidence.json"
    path.write_text(json.dumps(proof))
    return {"source": source, "path": path.name, "sha256": audit.sha(path)}


@pytest.mark.parametrize("source", ["typed_u", "bound_plan", "scene", "receipt"])
def test_matching_external_effect_does_not_promote_original_text(tmp_path, source):
    data = measurement()
    ops = data[0]["expected"][0]["operations"]
    result = assess(data, export_effect(data, tmp_path, ops, source), tmp_path)
    assert result["state"] == source
    assert result["effect"]["state"] == "match"
    assert not result["fixed145"]


def test_contrary_observed_role_overrides_plausible_words(tmp_path):
    data = swap()
    ops = deepcopy(data[0]["expected"][0]["operations"])
    ops[1]["destination"] = "different"
    result = assess(data, export_effect(data, tmp_path, ops, "receipt"), tmp_path)
    assert result["language"]["kind"] == "text_evidence"
    assert not result["fixed145"]
    assert result["state"] == "conflict"
    assert "observed_effect_differs" in result["flags"]


@pytest.mark.parametrize("issue", ["goal", "digest", "confirmed", "complete", "bad_source", "traversal", "no_record"])
def test_missing_or_unrelated_receipts_do_not_count(tmp_path, issue):
    data = swap()
    proof = export_effect(
        data,
        tmp_path,
        data[0]["expected"][0]["operations"],
        "receipt",
        confirmed=issue != "confirmed",
        complete=issue != "complete",
    )
    if issue == "goal":
        proof["goal_id"] = "unrelated"
    if issue == "digest":
        proof["sha256"] = "invalid"
    if issue == "bad_source":
        proof["source"] = "model"
    if issue == "traversal":
        proof["path"] = "../fake.json"
    if issue == "no_record":
        proof.pop("path")
    result = assess(data, proof, tmp_path)
    assert result["state"] == "insufficient"
    assert not result["fixed145"]


def test_unordered_peers_do_not_license_reordering_close_or_adding_members():
    branches = audit.annotation("~PickandPlace:cup:inside:drawer,PickandPlace:apple:inside:drawer,Close:drawer")
    first, second, last = branches[0]["operations"]
    assert audit.operation_match(branches, [second, first, last]) == "match"
    for ops in ([last, second, first], [first, first, last], [first, last], [first, second, second, last]):
        assert audit.operation_match(branches, ops) == "conflict"


def test_explicit_alternatives_and_unknown_shapes():
    branches = audit.annotation("Pick:pear,Pick:banana|Pick:banana,Pick:pear")
    assert audit.operation_match(branches, branches[1]["operations"]) == "match"
    assert audit.operation_match(branches, [{"action": "Pick", "source": {"ids": [4]}}]) == "unmapped"
    assert audit.operation_match(branches, ["Pick:pear", "Pick:banana"]) == "unmapped"
    assert audit.operation_match(branches, [{"action": "Pick", "source": "pear", "count": 5}]) == "unmapped"
    assert audit.operation_match(audit.annotation("cancelled"), [{"action": "Pick", "source": "pear"}]) == "conflict"


def test_unmapped_control_movement_is_not_credited(tmp_path):
    data = control("cancel")
    proof = export_effect(data, tmp_path, [{"action": "Pick", "source": "apple"}], "receipt")
    assert assess(data, proof, tmp_path)["state"] == "conflict"


def control(intent):
    label = {"cancel": "cancelled", "status": "status:plan_only", "clarify": "needs_clarification"}[intent]
    previous = [step("p1", "pick apple")]
    row, t, p = dialogue(
        previous,
        [],
        [],
        "Pick:apple",
        label,
        label.split(":")[0] if intent != "clarify" else None,
        "control",
        intent=intent,
    )
    t.update(
        language_reply={"cancel": "已取消", "status": "尚未执行", "clarify": "请说明哪个对象？"}[intent],
        current_goal="" if intent == "cancel" else p["current_goal"],
        lifecycle="cancelled" if intent == "cancel" else "pending",
        pending=deepcopy(previous) if intent == "status" else [],
    )
    t["ordered"]["activated"] = False
    return row, t, p


@pytest.mark.parametrize("intent", ["cancel", "status"])
def test_control_preserves_target_and_actual_plan(intent):
    row, t, p = control(intent)
    assert assess((row, t, p))["fixed145"]
    t["pending"] = [step("n1", "pick a different thing")]
    assert not assess((row, t, p))["fixed145"]


def test_clarification_with_an_unaccepted_proposal_is_not_action_evidence():
    data = control("clarify")
    t = data[1]
    t["cd"]["decision"]["steps"] = [{"id": "p1"}]
    assert assess(data)["state"] == "clarification_compatible"
    t["ordered"]["activated"] = True
    assert assess(data)["state"] == "conflict"


def test_legacy_probe_and_calibrated_slice_remain_independent():
    data = swap()
    data[0]["family"] = None
    result = assess(data)
    assert result["language"]["kind"] == "text_evidence"
    assert result["fixed145"] is None
    assert result["state"] == "insufficient"
    assert "outside_calibrated_145" in result["flags"]


def test_same_ledger_never_certifies_an_incomplete_environment():
    data = swap()
    data[1]["environment_error"] = {"code": "unavailable"}
    result = assess(data)
    assert result["state"] == "environment_blocked"
    assert not result["fixed145"]


def test_effective_operation_comparison_does_not_require_rendered_text():
    row, t, p = swap()
    row["family"] = None
    t["effective"] = None
    ops = row["expected"][0]["operations"]
    for seq in [t["ordered"]["prior"], p["pending"], t["ordered"]["final"], t["pending"]]:
        for s in seq:
            s["operations"] = [ops[0] if s["id"] == "p2" else ops[1]]
    result = assess((row, t, p))
    assert result["state"] == "ordered_plan"
    assert result["fixed145"] is None
    assert result["effect"]["state"] == "absent"


def test_legacy_probe_is_supplemental_and_cannot_mutate_candidate():
    _, t, p = swap()
    original = deepcopy(t)
    probe = lambda _, turn, prev: {
        "mark": turn["intent"],
        "assessment": bool(turn["cd"]["decision"].get("change")),
        "reasons": [],
        "goal_link": "same",
    }
    raw, adapted = audit.probes({}, t, p, probe, audit.inspect_order(t, p))
    assert t == original
    assert raw["mark"] == "update" and not raw["assessment"]
    assert adapted["mark"] == "revise" and adapted["assessment"]


def test_fixed_history_excludes_setup_and_rejects_changed_source(tmp_path):
    row, t, p = swap()
    case = row["case"]
    cases = {case: {"turns": [[s["user"], s["original_expected"]] for s in [p, t]]}}
    path = tmp_path / "prompts.jsonl"
    path.write_text(json.dumps({"case": case, "previous": p, "turns": [t]}))
    with pytest.raises(ValueError, match="fixed-history"):
        audit.candidate_turns(tmp_path, cases, "continuous")
    _, observed, log, _ = audit.candidate_turns(tmp_path, cases, "fixed-history")
    assert list(observed) == [(case, 2)]
    assert [x["setup"] for x in log] == [True, False]
    cases[case]["turns"][1][0] = "tampered"
    with pytest.raises(ValueError, match="diverges"):
        audit.candidate_turns(tmp_path, cases, "fixed-history")


def test_immutable_output_directory_and_duplicate_keys(tmp_path):
    with pytest.raises(FileExistsError):
        audit.save(tmp_path, {}, {})
    with pytest.raises(ValueError, match="Duplicate"):
        audit.indexed([{"case": "x", "turn": 1}] * 2)


def test_pair_categories_preserve_incomplete_denominator():
    old = {"calibrated": {"kind": "text_evidence"}, "original": {"assessment": "language_evidence"}}
    assert audit.comparison(None, {}, True) == "baseline_not_run"
    for state in ("not_run", "environment_blocked"):
        assert audit.comparison(old, {"state": state}, True) == state
    assert audit.comparison(old, {"state": "insufficient", "fixed145": False}, True) == "insufficient"
    assert audit.comparison(old, {"state": "conflict", "fixed145": False}, True) == "regressed"


def test_distance_update_cannot_rebind_the_destination():
    data = measurement()
    turn = data[1]
    for items in (turn["pending"], turn["ordered"]["final"]):
        items[0]["roles"]["destination"] = {"ids": [17]}
    assert "undeclared_change:roles" in assess(data)["flags"]


def test_missing_declared_dependency_is_never_silently_ignored():
    data = close()
    turn = data[1]
    turn["cd"]["decision"]["steps"][1]["after"] = ["p1"]
    assert "declared_dependency_lost" in assess(data)["flags"]


def test_unmapped_effect_cannot_hide_behind_good_language(tmp_path):
    data = swap()
    proof = export_effect(data, tmp_path, [{"skill": "grasp"}])
    result = assess(data, proof, tmp_path)
    assert result["state"] == "insufficient"
    assert not result["fixed145"]


def test_candidate_with_invalid_source_hash_is_rejected(tmp_path):
    (tmp_path / "scope.json").write_text('{"source_sha256":"changed"}')
    with pytest.raises(ValueError, match="another source"):
        audit.candidate_turns(tmp_path, {}, "continuous")
