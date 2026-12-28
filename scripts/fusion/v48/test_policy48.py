"""Target, evidence and lifecycle checks with no external services."""

import json
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import patch

import evidence48 as receipts
import policy48 as mod
import pytest
from paths46 import digest
from test_policy47 import history, options, snapshot

from robot_agent_brain.context_v3.contracts import Pointer
from robot_agent_brain.context_v3.manifest import entry


def frame():
    return receipts.Frame(
        NS(trace={}, engine=NS(names=NS(revision="a"))),
        {
            "kind": receipts.MISSING,
            "operation": "remove",
            "name": "porcelain",
            "step": "k",
            "instruction": "remove porcelain",
            "catalog": "a",
        },
        enabled=True,
    )


def test_cannot_retarget_after_change_or_retirement():
    ctx = frame()
    view = snapshot()
    assert mod.valid_offer(view, ctx) == ctx.previous
    ctx.previous["catalog"] = "b"
    assert not mod.valid_offer(view, ctx)
    ctx = frame()
    ctx.previous["step"] = "another"
    assert not mod.valid_offer(view, ctx)
    ctx = frame()
    view.pending[0].instruction = "replace porcelain"
    assert not mod.valid_offer(view, ctx)


def test_offer_exactly_one_lookup_and_no_untyped_resume():
    ctx = frame()
    v = snapshot("again")
    ctx.hook.lab = NS(world=NS(world=dict))
    token = mod.ACTIVE.set(ctx)
    try:
        _, payload, schema = mod.contract(v, mod.prior.classify(v, history()))
        assert "retry" not in options(schema)
        assert {"change_target", "new_task", "retry_lookup"} <= options(schema)
        assert "memory" in payload and "unfulfilled_edit" in payload
        with patch.object(receipts, "absent", return_value=True) as checked:
            r = mod.adapt(v, None, {"intent": "retry_lookup"}, schema)
            assert r["intent"] == "clarify" and ctx.retry
            checked.assert_called_once()
        with (
            patch.object(receipts, "absent", return_value=False),
            pytest.raises(ValueError, match="stale"),
        ):
            mod.adapt(v, None, {"intent": "retry_lookup"}, schema)
    finally:
        mod.ACTIVE.reset(token)


def test_distinguish_two_roles_by_receipt():
    v = snapshot()
    memory = {
        "recent": [{"steps": [{"roles": {"reference": "r5", "created_set": "r6"}}]}]
    }
    a = Pointer((32,), ("tool",), 2, "self")
    b = Pointer((55,), ("tool",), 2, "self")
    v = replace(
        v, memory_json=json.dumps(memory), by_alias={}, pointers={"r5": a, "r6": b}
    )
    assert mod.compact_roles(v) == {"original_reference": "r5", "newly_created": "r6"}
    assert not mod.compact_roles(replace(v, pointers={"r5": a, "r6": a}))
    assert not mod.compact_roles(replace(v, pointers={"r5": a}))


@pytest.mark.parametrize(
    "quote",
    [
        "不要取消",
        "Don't cancel",
        "不取消",
        "取消吗？",
        "取消再抓起一个物体",
        "取消并删除苹果",
    ],
)
def test_withdraw_cannot_silence_conflict(quote):
    with pytest.raises(ValueError):
        mod.withdraw(quote, 1)
    with pytest.raises(ValueError):
        mod.withdraw(quote, 2)


def test_receipt_guard(tmp_path):
    scene = {"version": 2}
    ctx = frame()
    ptr = {"key": "r", "hash": digest(ctx.previous)}
    r = {
        "session": "s",
        "request": "r",
        "published_revision": 5,
        "before": scene,
        "after": scene,
        "commits": 0,
        "result": {"executed": False},
        "dialogue48": ctx.previous,
    }
    path = tmp_path / "requests" / digest("r") / "receipt.json"
    path.parent.mkdir(parents=True)
    current = tmp_path / "current.json"
    current.write_text(json.dumps({"revision": 5}))
    (tmp_path / "dialogue48.json").write_text(json.dumps(ptr))
    lab = NS(current=current, sid="s", world=NS(world=lambda: scene))
    path.write_text(json.dumps(r))
    assert receipts.last_receipt(lab) == ctx.previous
    for k, value in {
        "session": "s2",
        "request": "old",
        "published_revision": 4,
        "before": {},
        "after": {},
        "commits": 1,
        "staged_writes": 1,
        "result": {"executed": True},
        "dialogue48": {"modified": True},
    }.items():
        path.write_text(json.dumps({**r, k: value}))
        assert receipts.last_receipt(lab) is None


def test_rollback_when_u_changes_the_other_instance():
    obj = lambda n, x: {"object_id_in_scene": n, "value": x}
    row = {
        "commits": 1,
        "before": {"objects": [obj(1, 4), obj(2, 5)]},
        "after": {"objects": [obj(1, 4), obj(2, 6)]},
    }
    ctx = frame()
    token = mod.ACTIVE.set(ctx)
    lab = NS(_denied_result=lambda row: {"reply": "aborted"})
    try:
        with patch.object(mod.prior, "check_scope", return_value=None):
            ctx.expected_id = 2
            assert mod.check_scope(lab, row, ctx.hook) is None
            ctx.expected_id = 1
            assert (
                mod.check_scope(lab, row, ctx.hook)["error"]["code"]
                == "context_target_mismatch"
            )
    finally:
        mod.ACTIVE.reset(token)


def test_sandbox_restores_hooks():
    orig = entry.prepare
    with mod.activate():
        assert entry.prepare is mod.prepare
    assert entry.prepare is orig
    assert mod.ACTIVE.get() is None


@pytest.mark.parametrize(
    "answer",
    [
        "好的",
        "OK",
        "红色的",
        "the blue one",
        "最左边的那个",
        "do not cancel my request",
    ],
)
def test_incorrect_cancellation_response_cannot_replace_an_answer(answer):
    with pytest.raises(ValueError):
        mod.withdraw(answer, 1)


@pytest.mark.parametrize(
    "request_text", ["新增一个手套", "add a glove", "移到桌上", "put it in the bowl"]
)
@pytest.mark.parametrize("op", ["remove", "update_properties"])
def test_new_action_does_not_borrow_a_failed_edit(request_text, op):
    name = "glove" if request_text.isascii() else "手套"
    ctx = frame()
    ctx.session = NS(pipeline=NS(asset_catalog=None))
    saved = {
        "name": "porcelain",
        "operation": op,
        "instruction": "remove porcelain" if op == "remove" else "paint porcelain red",
    }
    from robot_agent_brain.semantics import noun_index

    with patch.object(noun_index, "named_assets", return_value=(name,)):
        decision = mod.retarget(ctx, snapshot(request_text), saved, name)
    assert decision["intent"] == "clarify" and ctx.revision is None


def test_permission_cannot_launder_new_predicate_even_for_a_bad_model():
    from robot_agent_brain.context_v3 import manifest_safety as safety

    old = "remove porcelain"
    text = "add a glove"
    step = NS(
        key="x", origin=NS(revision=2), route="scene_edit", instruction="remove glove"
    )
    auth = {
        "instruction": step.instruction,
        "route": step.route,
        "quote": text,
        "previous": old,
        "prior_route": step.route,
        "changes": {"target": {"name": "glove"}},
    }
    ctx = frame()
    ctx.revision = ctx.previous, "glove", step.instruction
    run = NS(snapshot=snapshot(text), program=NS(actions=[step]))
    token = mod.ACTIVE.set(ctx)
    try:
        with patch.object(mod, "PERMISSIONS", return_value=auth):
            args = mod.permissions(ctx.session, run, step)
            assert args["quote"] == text
            with pytest.raises(ValueError):
                safety.StepAuthority.authorize("self", step, args)
    finally:
        mod.ACTIVE.reset(token)


@pytest.mark.parametrize(
    "name", ["蓝牙耳机", "黑莓", "金色菊", "red onion", "blackberry"]
)
def test_a_registered_compound_name_is_one_operand(name):
    from robot_agent_brain.semantics import noun_index

    ctx = frame()
    ctx.session = NS(pipeline=NS(asset_catalog=None))
    with patch.object(noun_index, "named_assets", return_value=(name,)):
        view = snapshot("I meant the " + name if name.isascii() else "我说的是" + name)
        assert mod.retarget(ctx, view, ctx.previous, name)["intent"] == "update"
        ctx.revision = None
        view = snapshot("the green " + name if name.isascii() else "是绿色的" + name)
        assert mod.retarget(ctx, view, ctx.previous, name)["intent"] == "clarify"
        assert not ctx.revision
