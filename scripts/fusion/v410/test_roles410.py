"""Offline checks for request-scoped projections. No model or scene writes."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import roles410 as r
from robot_agent_brain.context_v3 import projection
from robot_agent_brain.context_v3.contracts import Pointer
from robot_agent_brain.context_v3.manifest import diff, protocol
from robot_agent_brain.context_v3.manifest.state import ManifestState
from robot_agent_brain.context_v3.manifest.view import View

LAB = SimpleNamespace(sid="this-session")
GROUP = Pointer((84, 37, 61), ("coil", "disc", "pin"), 18, LAB.sid, (("a",), ("b",), ("c",)))


def view_for(ptr=GROUP):
    memory = {
        "recent": [{"turns_ago": 1, "outcome": "scene_updated", "steps": []}],
        "last_created_set": "r1",
        "references": {"r1": {"count": len(ptr.ids), "scope": "set"}},
    }
    return View(
        "Place the coil on the pin", LAB.sid, "new-turn", "version",
        projection._encoded(memory), ManifestState(owner=LAB.sid),
        {}, {"r1": ptr}, {}, frozenset(),
    )


def event(*old):
    def scene(ids):
        return {"objects": [{"object_id_in_scene": i} for i in ids]}
    return {"before": scene(old), "after": scene(GROUP.ids)}


def expand(view, receipt, live=GROUP):
    with patch.object(r, "receipt", return_value=receipt), patch.object(projection, "present", return_value=live):
        return r.expand_created(view, object(), LAB)


def test_singletons_are_scoped_subsets_and_retained_group_still_available():
    view = view_for()
    revised = expand(view, event())
    members = revised.memory["created_members"]["unique_by_kind"]
    assert revised.pointers["r1"] is GROUP
    assert set(view.pointers) == {"r1"}
    assert "created_members" not in view.memory
    for i, kind in enumerate(GROUP.kinds):
        p = revised.pointers[members[kind]]
        assert p == replace(GROUP, ids=(GROUP.ids[i],), kinds=(kind,), identity=(GROUP.identity[i],))
        assert revised.memory["references"][members[kind]]["members"] == {kind: 1}
        assert str(GROUP.ids[i]) not in revised.memory_json
    assert GROUP.owner not in revised.memory_json
    step = {"id": "n1", "quote": revised.current,
            "refs": {"source": members["coil"], "destination": members["pin"]}}
    raw = {"intent": "follow_up", "steps": [step]}
    diff.decode(raw, revised)
    with pytest.raises(ValueError):
        diff.decode(raw, view)
    step["refs"] = {"destination": "r1", "source": "r1"}
    with pytest.raises(ValueError):
        diff.decode(raw, revised)


def test_nonunique_types_do_not_gain_an_individual_grant():
    ptr = replace(GROUP, kinds=("coil", "pin", "coil"))
    revised = expand(view_for(ptr), event(), ptr)
    members = revised.memory["created_members"]["unique_by_kind"]
    assert set(members) == {"pin"}
    assert revised.pointers[members["pin"]].ids == (37,)


@pytest.mark.parametrize("changes", [
    {"fresh": True}, {"candidates": frozenset({"r1"})}, {"by_alias": {"p1": object()}},
    {"owner": "another"}, {"blocked": "lease"}, {"pointers": {}},
    {"pointers": {"r1": replace(GROUP, hand="arm1")}},
])
def test_no_new_grants_on_noneligible_view(changes):
    original = replace(view_for(), **changes)
    assert expand(original, event()) is original


def test_verified_receipt_and_live_identity_are_both_required():
    original = view_for()
    assert expand(original, None) is original
    assert expand(original, event(GROUP.ids[1])) is original
    with pytest.raises(ValueError, match="context_reference_stale"):
        expand(original, event(), replace(GROUP, identity=()))


def test_roles_follow_last_turn_only_and_reject_expired_references():
    view = view_for()
    ptrs = {f"r{i}": r.subset(GROUP, [oid]) for i, oid in enumerate(GROUP.ids, 1)}
    def turn(age, anchor, created):
        roles = {"reference": anchor, "created_set": created}
        return {"turns_ago": age, "steps": [{"roles": roles}]}
    previous, latest = turn(2, "r2", "r3"), turn(1, "r1", "r2")
    view = replace(view, pointers=ptrs, memory_json=projection._encoded({"recent": [previous, latest]}))
    assert r.latest_roles(view) == {"original_reference": "r1", "newly_created": "r2"}
    assert len(view.memory["recent"]) == 2
    assert not r.latest_roles(replace(view, memory_json=projection._encoded({"recent": [previous]})))
    assert not r.latest_roles(replace(view, pointers={"r2": ptrs["r2"]}, expired={"r1": ptrs["r1"]}))


def test_activation_preserves_wire_and_restores_previous_handler():
    before = r.entry.build, r.policy48.contract, r.policy48.compact_roles
    view = expand(view_for(), event())
    schema = protocol.wire(view)
    payload = {"memory": view.memory}
    with patch.object(r.policy48, "contract", return_value=("", payload, schema)) as base, r.activate():
        token = r.ACTIVE.set(SimpleNamespace(enabled=True))
        try:
            prompt, data, wire = r.policy48.contract(view, "scope")
            assert "created_members" in prompt
            assert data is payload and wire is schema
            base.assert_called_once()
        finally:
            r.ACTIVE.reset(token)
    assert before == (r.entry.build, r.policy48.contract, r.policy48.compact_roles)
