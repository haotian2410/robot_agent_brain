"""Check candidate identity/receipt handling without using an LLM."""

from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from catalog_answer46 import attach, exact_label, labels, menu_for, select_choice
from robot_agent_brain.context_v3.manifest.protocol import Item, Manifest
from paths46 import ROOT, digest, save
from uuid import uuid4


def variant(n, name):
    return dict(name=name, asset_key="model:" + str(n), ref="$LIBRARY_SERVER/" + str(n))


OPTIONS = [variant(1011, "sample"), variant(32, "long_sample")]


@pytest.mark.parametrize(
    "text,name,n",
    [
        ("我选 long_sample", "long_sample", 32),
        ("我选 long sample", "long_sample", 32),
        ("I choose #32.", "long_sample", 32),
        ("Choose sample", "sample", 1011),
        ("I choose long-SAMPLE.", "long_sample", 32),
        ("#1011", "#1011", 1011),
        ("#32", "sample", None),
        ("#1011 and #32", "#1011", None),
        ("#10111", "#1011", None),
        ("unknown_sample", "sample", None),
        ("long_sample", "sample", None),
        ("long_sample / sample", "sample", None),
        ("#32", "#123", None),
        ("", "#32", None),
    ],
)
def test_evidence(text, name, n):
    item = Item("p1", quote=text, edit={"target": {"name": name}})
    m = Manifest("update", steps=(item,))
    with pytest.raises(ValueError) if n is None else nullcontext():
        chosen = select_choice(OPTIONS, item.edit, text)
        assert chosen["asset_key"] == f"model:{n}"
        revised = exact_label(m, "p1", dict(variants=OPTIONS))
        assert revised.steps[0].edit["target"]["name"] in text
        assert m.steps[0].edit["target"]["name"] == name
        assert revised.steps[0].quote == item.quote
        assert exact_label(replace(m, intent="cancel"), "p1", dict(variants=OPTIONS)).intent == "cancel"


def test_names_in_common_are_never_inherited():
    twin = [variant(76, "duplicate"), variant(217, "duplicate")]
    assert set(labels(twin)) == {"#76", "#217"}
    assert select_choice(twin, {"target": {"name": "#76"}}, "我选 #76")["asset_key"] == "model:76"
    with pytest.raises(ValueError):
        select_choice(twin, {"target": {"name": "duplicate"}}, "我选 duplicate")


@pytest.mark.parametrize(
    "delta",
    [
        None,
        {},
        {"target": {"name": None}},
        {"target": {"name": "sample", "count": 2}},
        {"reference": {"name": "sample"}},
    ],
)
def test_menu_cannot_change_scope(delta):
    with pytest.raises(ValueError):
        select_choice(OPTIONS, delta, "sample")


@pytest.mark.parametrize(
    "menu,fresh,code,restore",
    [
        (True, False, "context_schema_invalid", True),
        (True, False, "catalog_choice_missing", True),
        (True, True, "context_schema_invalid", False),
        (False, False, "context_schema_invalid", False),
        (True, False, "provider_error", False),
        (True, False, "scene_version_conflict", False),
    ],
)
def test_restore_failed_menu_answer_only(menu, fresh, code, restore):
    from guarded46 import GuardedLab

    hook = NS(trace={"pending_catalog_choice": "token"} if menu else {})
    lab = GuardedLab.__new__(GuardedLab)
    row = {
        "result": {"outcome": "failed", "error": {"code": code}},
        "before": {},
        "after": {},
        "new_task": fresh,
        "commits": 0,
    }
    response = lab.reject_staged(row, hook)
    if restore:
        assert not response["executed"] and not response["dispatchable"]
        assert response["error"]["code"] == code and "取消" in response["reply"]
    else:
        assert response is None


@pytest.mark.parametrize("change", ["key", "goal", "revision", "catalog", "scene"])
def test_menu_is_versioned_and_session_scoped(change):
    root = ROOT / "regression/menu" / uuid4().hex
    p = NS(route="scene_edit", depends_on=[], origin=NS(turn="r1"), canonical={"id": "private"}, key="k1")
    view = NS(
        fresh=False,
        blocked=False,
        owner="s1",
        pending=[p],
        state=NS(state="waiting_user", goal_id="g1", revision=1),
    )
    world = {"revision": 1}
    lab = NS(current=root / "current.json", sid="s1", world=NS(world=lambda: world))
    hook = NS(
        trace={"unresolved_variants": OPTIONS, "slots": {"target": {"name": "test"}}},
        engine=NS(names=NS(revision="v1")),
    )
    event = dict(
        session="s1",
        request="r1",
        before=world,
        after=world,
        commits=0,
        published_revision=0,
        result={
            "error": {"code": "asset_ambiguous"},
            "outcome": "clarification_required",
            "metrics": {
                "context_decomposition": {
                    "revision": {"goal_id": "g1", "revision": 1, "order": ["k1"], "turn": "r1"}
                }
            },
        },
    )
    attach(event, hook)
    event["catalog_offer"][change] = "expired"
    save(lab.current, {"revision": 0})
    save(root / "requests" / digest("r1") / "receipt.json", event)
    with pytest.raises(ValueError, match="stale"):
        menu_for(lab, view, hook)
    view.fresh = True
    assert menu_for(lab, view, hook) is None
