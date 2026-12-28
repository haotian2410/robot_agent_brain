"""CPU-only integration tests. Run with the frozen V4.5 parser on PYTHONPATH."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import slots410
from geometry_r3 import CURRENT
from roles_r3 import Ledger
from runtime46 import B, TruthSlots, compile_one, mock_clear
from stanza_slots import Abstain, _norm
from transfer import roles


@pytest.fixture(scope="module")
def parser():
    with patch.object(roles, "PROJECT", B):
        roles.glossary.cache_clear()
        yield TruthSlots().configure(False)
        roles.glossary.cache_clear()


@pytest.fixture
def rows():
    return [
        dict(id=1, name="fruit", label="水果", kind="fruit"),
        dict(
            id=2,
            name="target",
            label="目标",
            kind="target",
            _goal_relation="inside",
            _nominal_tags=["盒子"],
        ),
    ]


def bind(parser, text, rows):
    source = _norm(text)
    parser.trace = {}
    obs = dict(objects=rows, observation_id="sample")
    snapshot = deepcopy(obs)
    ledger = Ledger(text, SimpleNamespace(extract=lambda text: []), {})
    token = CURRENT.set(ledger)
    try:
        before = TruthSlots._bind_pair
        with slots410.activate():
            params = parser._ground(
                "PickAndPlace", source, parser.parse(source), rows, 1
            )
            data = compile_one("PickAndPlace", params, obs, 1, text, mock_clear(obs, 1))
            assert not data["executed"] and not data["dispatchable"]
            return data["plan"]["skills"][0]
    finally:
        CURRENT.reset(token)
        assert TruthSlots._bind_pair is before
        assert slots410._ACTIVE.get() is None
        assert obs == snapshot


@pytest.mark.parametrize(
    "text,side",
    [
        ("把水果放到目标中", "inside"),
        ("把fruit放到target", "inside"),
        ("把水果放到盒子里", "inside"),
        ("把水果放到目标右边", "right"),
        ("把水果放到目标上", "on"),
    ],
)
def test_evidence_and_explicit_relation_priority(parser, rows, text, side):
    step = bind(parser, text, rows)
    assert (step["item"], step["target"], step["relation"]) == (1, 2, side)
    assert "distance_m" not in step


@pytest.mark.parametrize(
    "text,side,metres",
    [
        ("把水果放到目标前面15厘米", "front", 0.15),
        ("把水果放到目标后面10cm", "behind", 0.1),
        ("把水果放到目标左边20CM", "left", 0.2),
    ],
)
def test_quantity_reaches_preview_unchanged(parser, rows, text, side, metres):
    step = bind(parser, text, rows)
    assert (step["relation"], step["distance_m"]) == (side, metres)
    plan = {"skills": [step]}
    place = dict(target=2, relation=side, distance_m=metres)
    preview = dict(arm="arm1", parameters=dict(PickUp=dict(target=1), PlaceOn=place))
    slots410._verify(preview, plan)
    place["distance_m"] *= 2
    with pytest.raises(ValueError, match="light_distance_changed"):
        slots410._verify(preview, plan)


@pytest.mark.parametrize(
    "text",
    [
        "把水果放到目标左边10厘米或者20厘米",
        "把水果放到目标里面10厘米",
        "把水果放到目标左边10厘米再拿回来",
        "把水果放到目标左边，中心间距15厘米",
        "不要把水果放到目标中",
    ],
)
def test_no_loss_of_incompatible_conditions(parser, rows, text):
    with pytest.raises(Abstain):
        bind(parser, text, rows)


def test_missing_affordance_and_ambiguous_secondary_noun(parser, rows):
    del rows[1]["_goal_relation"]
    with pytest.raises(Abstain):
        bind(parser, "把fruit放到target", rows)
    rows.append(
        dict(id=3, label="容器", name="vessel", kind="vessel", _nominal_tags=["盒子"])
    )
    with pytest.raises(Abstain):
        bind(parser, "把水果放到盒子里", rows)


def test_closed_prerequisite_preserved(parser, rows):
    rows[1]["open_state"] = "closed"
    with pytest.raises(Abstain, match="mechanism_prerequisite"):
        bind(parser, "把水果放到目标中", rows)
