from itertools import permutations
from types import SimpleNamespace as NS

import pytest
from test_manifest_diff import old

from robot_agent_brain.context_v3.contracts import Pointer
from robot_agent_brain.context_v3.manifest.effects import _remaining
from robot_agent_brain.context_v3.manifest.order import verify_order


def action(key, action, eid, ref):
    p = old(key, "fruit", "box", 2)
    p.canonical["task_intent"]["operations"] = [
        {"operation_id": "op-1", "task_type": action, eid: "y"}
    ]
    p.bindings = {"y": [ref]}
    if action in {"open", "close"}:
        p.canonical["task_intent"]["entities"][1]["semantic_name"] = "drawer"
        if eid == "reference":
            p.canonical["task_intent"]["operations"][0]["target"] = "x"
            p.bindings["x"] = [ref + 40]
    return p


def test_only_bound_mechanism_creates_an_access_dependency():
    rows = [
        action("open", "open", "reference", 12),
        old("a", "pear", "box", 2),
        old("b", "cherry", "box", 3),
        action("close", "close", "target", 12),
    ]
    for keys in permutations(["open", "a", "b", "close"]):
        if keys.index("open") < keys.index("a") < keys.index("close"):
            verify_order(rows, list(keys))
        else:
            with pytest.raises(ValueError, match="context_step_dependency_invalid"):
                verify_order(rows, list(keys))
    verify_order(rows, ["b", "open", "close"])
    verify_order(rows, ["open", "a", "b"])
    with pytest.raises(ValueError, match="context_step_dependency_invalid"):
        verify_order(rows, ["a", "b", "close"])


def test_held_source_is_not_a_free_permutation():
    rows = [action("pick", "grasp", "target", 2), old("place", "pear", "box", 2)]
    with pytest.raises(ValueError, match="context_step_dependency_invalid"):
        verify_order(rows, ["place", "pick"])
    rows[0].bindings = {"y": [88]}
    verify_order(rows, ["place", "pick"])


@pytest.mark.parametrize(
    "outcome,role,proved",
    [
        ("plan_ready", "destination", True),
        ("failed", "destination", False),
        ("plan_ready", "source", False),
    ],
)
def test_static_landmark_has_an_identity_witness_not_an_anticipated_pose(
    outcome, role, proved
):
    a, b = old("one", "cherry", "box", 2), old("two", "pear", "box", 3)
    ptr = Pointer(
        ids=(12,), kinds=("box",), scene_id=1, owner="A", identity=((12, "box"),)
    )
    for part in [a, b]:
        part.roles["destination"] = ptr
        part.bindings["y"] = [12]
    b.depends_on["destination"] = a.key
    b.origin.result_roles["destination"] = role
    b.origin.after = [a.key]
    run = NS(facts=[], segments=[NS(outcome=outcome, parts=[a, b])])
    _, next_b = _remaining(run, NS())
    assert (next_b.grants.get("destination") == ptr) == proved
    assert ("destination" in next_b.depends_on) != proved
    assert next_b.origin.after == [a.key]
    assert b.depends_on["destination"] == a.key
