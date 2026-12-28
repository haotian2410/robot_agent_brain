"""Offline maintenance tests for the per-command scene transaction and evidence."""

from copy import deepcopy
from uuid import uuid4

import pytest

from atomic46 import AtomicLab, session_lease, excluded
from ols46 import UNSUPPORTED
from paths46 import ROOT, read
from prefix46 import selected, equivalent
from service46 import EMPTY, Lab
from walkthrough46 import delta


@pytest.fixture(scope="module")
def lab():
    instance = AtomicLab(ROOT / "regression" / "transaction" / uuid4().hex)
    yield instance
    instance.close()


@pytest.mark.parametrize(
    "result,staged,should_abort",
    [
        ({"error": {"code": UNSUPPORTED}}, 0, True),
        ({"error": {"code": UNSUPPORTED}}, 1, True),
        ({"outcome": "failed"}, 1, True),
        ({"run_status": "blocked"}, 1, True),
        ({"outcome": "clarification_required"}, 1, True),
        ({"outcome": "clarification_required"}, 0, False),
        ({"outcome": "scene_updated"}, 1, False),
        ({"outcome": "plan_ready"}, 0, False),
    ],
)
def test_cancel_entire_failed_turn(result, staged, should_abort):
    assert excluded(result, staged) == should_abort


def test_same_session_busy(lab):
    lab.start()
    initial = read(lab.current)
    with session_lease(lab.current.parent):
        with pytest.raises(RuntimeError, match="task_busy"):
            lab.turn("caller")
    assert read(lab.current) == initial
    assert not (lab.current.parent / "in_flight.json").exists()


def test_pause_on_incomplete_ledger(lab, monkeypatch):
    sid = lab.start()
    original = read(lab.current)

    def stop(*args, **kwargs):
        raise RuntimeError("fault during private turn")

    monkeypatch.setattr(Lab, "turn", stop)
    with pytest.raises(RuntimeError, match="fault during private turn"):
        lab.turn("caller")
    assert read(lab.current) == original and (lab.current.parent / "in_flight.json").exists()
    with pytest.raises(RuntimeError, match="transaction_requires_reconciliation"):
        lab.turn("retry")
    with pytest.raises(RuntimeError, match="transaction_requires_reconciliation"):
        lab.start(EMPTY, sid)
    assert lab.start() != sid
    assert read(lab.current)["revision"] == 0


def test_stale_allocator_and_scene(lab):
    sid = lab.start()
    initial = read(lab.current)
    lab.world.next_id += 1
    with pytest.raises(ValueError, match="scene_version_conflict"):
        lab.turn("caller")
    assert read(lab.current) == initial
    changed = dict(EMPTY, scene_version=2)
    with pytest.raises(ValueError, match="scene_version_conflict"):
        lab.start(changed, sid)


def test_untrusted_session_id(lab):
    with pytest.raises(ValueError, match="invalid_session"):
        lab.start(EMPTY, "../1234")


def test_deny_result_references_only_old_state(lab):
    lab.start()
    row = dict(
        result=dict(
            error={"code": UNSUPPORTED},
            commitReceipts=[{"id": "old"}],
            response_language="en-US",
            executed=True,
            artifacts=["internal"],
        ),
        before=EMPTY,
    )
    denial = lab._denied_result(row)
    assert not denial["commitReceipts"] and not denial["artifacts"]
    assert not denial["executed"] and not denial["dispatchable"]
    assert denial["scene_version"] == EMPTY["scene_version"]
    assert "unchanged" in denial["reply"] and denial["error"]["code"] == UNSUPPORTED


def test_replay_audit_scope():
    groups = selected()
    assert len(groups) == 77 and sum(len(g) for g in groups) == 136
    assert all(g[0]["turn"] == 1 and g[-1]["reference"] for g in groups)
    assert len({tuple(g[0]["case"]) for g in groups}) == len(groups)


def test_only_new_ids_may_move():
    fixed = read(ROOT / "inputs/scenes/table.json")
    old = read(ROOT / "ols_policy/inputs.json")[0]["before"]
    changed = deepcopy(old)
    next(x for x in changed["objects"] if x["object_id_in_scene"] == 8)["object_id_in_scene"] = 18
    assert delta(changed, old) == dict(added=[8], removed=[18], changed=[])
    assert equivalent(changed, old, fixed) == "allocator_only"
    assert equivalent(changed, old, old) == "different"
    changed["objects"][-1]["components"].append({"component_type": "Unknown", "properties": {}})
    assert equivalent(changed, old, fixed) == "different"
