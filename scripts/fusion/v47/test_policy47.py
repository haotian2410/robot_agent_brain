"""Protocol and capability tests, offline only."""

import json
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import patch

import policy47 as policy
import pytest

from robot_agent_brain.context_v3.contracts import Pending, Pointer, StepOrigin
from robot_agent_brain.context_v3.manifest import entry, protocol
from robot_agent_brain.context_v3.manifest.state import ManifestState
from robot_agent_brain.context_v3.manifest.view import View
from robot_agent_brain.models.qwen_http import QwenProviderError


def snapshot(text="apply an unrelated change"):
    state = ManifestState(owner="self", state="waiting_user", goal_id="g")
    p = Pending(
        key="k",
        route="scene_edit",
        instruction="remove porcelain",
        origin=StepOrigin(
            goal_id="g", turn="old", quote="remove porcelain", span=(0, 16)
        ),
    )
    payload = {
        "goal_state": "waiting_user",
        "pending": [{"id": "p1", "instruction": p.instruction}],
        "pending_question": {"select": "missing role", "goal": "pending"},
    }
    return View(
        text,
        "self",
        "this",
        "fingerprint",
        json.dumps(payload),
        state,
        {"p1": p},
        {},
        {},
        frozenset(),
    )


def history():
    record = NS(
        step_uid="k",
        goal_id="g",
        affected_ids=[],
        removed_ids=[],
        receipts=[],
        operation_ids=[],
        command_ids=[],
        confirmed=False,
        proposed=False,
        groups={},
        before_digest="a",
        scene_digest="a",
    )
    return [
        NS(
            context_facts=[NS(record=record, outcome="failed")],
            final_outcome="failed",
            executed=False,
            effect_evidence=NS(
                execution_effect="not_started",
                publication_state="none",
                scene_effect="none_confirmed",
                control_run_id=None,
                transaction_id=None,
            ),
        )
    ]


def options(schema):
    return {o["properties"]["intent"]["enum"][0] for o in schema["anyOf"]}


def test_projection_is_read_only():
    v = snapshot()
    old = v.memory
    scope = policy.classify(v, history())
    assert scope.dormant == "p1"
    _, payload, schema = policy.contract(v, scope)
    assert "editable" not in payload and "pending_question" not in payload["memory"]
    assert not options(schema) & {"update", "confirm", "retry", "replace_argument"}
    assert {"new_task", "task_progress", "clarify", "cancel"} <= options(schema)
    assert v.memory == old and len(v.pending) == 1


@pytest.mark.parametrize(
    "slot",
    [
        "candidates",
        "unresolved",
        "canonical",
        "blocked",
        "fresh",
        "partial",
        "unknown",
        "digest",
        "committed",
        "command",
        "receipt",
        "proposed",
    ],
)
def test_no_quarantine_of_live_or_unsafe_state(slot):
    v = snapshot()
    events = history()
    e = events[0]
    record = e.context_facts[0].record
    if slot in {"fresh", "blocked", "candidates"}:
        v = replace(
            v,
            **{
                slot: {
                    "fresh": True,
                    "blocked": "conflict",
                    "candidates": frozenset(["r1"]),
                }[slot]
            },
        )
    elif slot == "unresolved":
        v.pending[0].unresolved = "target"
    elif slot == "canonical":
        v.pending[0].canonical = {"status": "accepted"}
    elif slot == "partial":
        v.state.revisions.append(NS(goal_id="g", completed=["k0"]))
    elif slot == "unknown":
        e.effect_evidence.execution_effect = "unknown"
    elif slot == "digest":
        record.scene_digest = "b"
    elif slot == "committed":
        record.affected_ids.append(2)
    elif slot == "command":
        record.command_ids.append(11)
    elif slot == "receipt":
        record.receipts.append(17)
    else:
        record.proposed = True
    assert policy.classify(v, events).dormant is None


def test_explicit_retry_only():
    v = snapshot("请重试")
    scope = policy.classify(v, history())
    _, _, schema = policy.contract(v, scope)
    assert "retry" in options(schema)
    got = policy.adapt(v, scope, {"intent": "retry"}, schema)
    assert got == {"intent": "update", "quote": v.current, "steps": [{"id": "p1"}]}


def test_noun_spans_and_replay():
    catalog = NS(
        models=[
            NS(name=s, display_name=s, display_name_chinese=None, aliases=[])
            for s in ("porcelain", "silk", "silver")
        ]
    )
    v = snapshot("I meant silk.")
    scope = policy.classify(v, history())
    _, _, schema = policy.contract(v, scope, catalog)
    wire = {
        "intent": "replace_argument",
        "role": "target",
        "old_name": "porcelain",
        "name": "silk",
    }
    obj = policy.adapt(v, scope, wire, schema)
    assert obj["steps"][0]["edit"] == {"target": {"name": "silk"}}
    for patch_data in (
        {"old_name": "remove"},
        {"old_name": "porc"},
        {"role": "reference"},
        {"name": "silver"},
    ):
        with pytest.raises(ValueError):
            policy.adapt(v, scope, {**wire, **patch_data}, schema)
    _, _, unsafe = policy.contract(
        replace(v, current="silk and silver"), scope, catalog
    )
    assert "replace_argument" not in options(unsafe)


@pytest.mark.parametrize("kind", ["other", "remaining"])
def test_exclusion_has_no_positive_target(kind):
    v = snapshot("Recolor the other instrument")
    ptr = Pointer((11,), ("tool",), 2, "self")
    m = {
        "goal_state": "completed",
        "previous_focus": "r3",
        "references": {"r3": {"members": {"tool": 1}}},
    }
    v = replace(v, memory_json=json.dumps(m), by_alias={}, pointers={"r3": ptr})
    scope = policy.classify(v, [])
    _, _, schema = policy.contract(v, scope)
    r = {"intent": kind, "base": "r3", "instruction": v.current}
    item = policy.adapt(v, scope, r, schema)
    assert item["steps"][0]["refs"] == {"exclude": "r3"}
    protocol.validate(item, protocol.wire(v, typed_progress=True))
    with pytest.raises(ValueError):
        policy.adapt(v, scope, {**r, "base": "r9"}, schema)


@pytest.mark.parametrize(
    "gap",
    [
        "，并且删除右边的两个。",
        "，不是左边。",
        "，再新增一件。",
        " to the left",
        " except the blue one",
        " 3 cm",
        "？",
    ],
)
def test_cannot_hide_a_constraint(gap):
    raw = {"intent": "new_task", "steps": [{"id": "n1", "quote": "Lift the tool"}]}
    assert policy.repair_citation(snapshot("Lift the tool" + gap), raw, {}) is raw


def test_outer_frame_and_no_retry():
    v = snapshot("Remove porcelain, thank you.")
    data = {"intent": "new_task", "steps": [{"id": "n1", "quote": "Remove porcelain"}]}
    audit = {}
    got = policy.repair_citation(v, data, audit)
    assert (
        got["steps"][0]["quote"] == v.current
        and audit["local_repair"] == "citation_frame"
    )
    p = NS(calls=[], planner_max_completion_tokens=20)
    with patch.object(
        p,
        "_call",
        create=True,
        side_effect=QwenProviderError("bad", code="model_output_truncated"),
    ) as request:
        with pytest.raises(QwenProviderError):
            policy.single(p, v, history=history(), revisions={}, catalog=None)
        assert request.call_count == 1


def test_activation_restored():
    prepare, read, compile_ = entry.prepare, entry.read, entry.compile_plan
    with policy.activate():
        assert entry.prepare is not prepare
    assert (entry.prepare, entry.read, entry.compile_plan) == (prepare, read, compile_)


@pytest.mark.parametrize(
    "text",
    [
        "别重试",
        "不要再试了",
        "Do not retry",
        "retry?",
        "继续删除其他所有物体",
        "请给我换成蓝色",
    ],
)
def test_no_retry_grant(text):
    assert not policy.authorize_retry(snapshot(text))
