"""Fixture-only checks. No network, Stanza initialization or asset service."""

from types import SimpleNamespace as NS

import pytest
import vocabulary49
from geometry_r3 import use_ledger
from roles_r3 import ColorClaim, Ledger
from slots46 import Names

from robot_agent_brain.contracts.turn import SceneEditPlan
from robot_agent_brain.semantics import attribute_evidence as attrs
from robot_agent_brain.semantics import noun_index

UNBOUND = "task_understanding_attribute_unbound"


def model(name, title, *aliases):
    return NS(
        name=name,
        display_name=name,
        display_name_chinese=title,
        tags=["道具"],
        aliases=aliases,
        category="object",
        asset_key=name,
    )


def catalog():
    return NS(
        revision="dev",
        models=[
            model("paper_crane", "纸鹤"),
            model("construction_machine", "起重机", "crane"),
        ],
    )


def lookup(text, assets):
    vocabulary = noun_index.reference_vocabulary(assets)
    return noun_index.reference_names(
        text, vocabulary, assets, {}, canonical_singles=True
    )["names"]


@pytest.mark.parametrize(
    "word", ["paper crane", "Paper Cranes", "paper-crane", "paper_crane"]
)
def test_compound_before_embedded_alias(word):
    sentence = f"Between the {word} and the crane."
    assets = catalog()
    original = lookup(sentence, assets)
    expected = {word: ["paper_crane"], "crane": ["construction_machine"]}
    with vocabulary49.activate():
        assert lookup(sentence, assets) == expected
        assert noun_index.named_assets(sentence, assets) == expected
    assert lookup(sentence, assets) == original


def test_registered_and_ambiguous_aliases_win():
    original = {"weather_vane": {"a"}, "weather vane": {"b", "c"}}
    merged = vocabulary49._spellings(original)
    assert merged["weather vane"] == {"b", "c"}
    assert "weather-vane" not in original


def exercise(
    text, *, prop="blue", selector=None, end=2, route="scene_edit", excluded=False
):
    assets = catalog()
    payload = SceneEditPlan.model_validate(
        {
            "operations": [
                {
                    "operation": "update_properties",
                    "target": "e",
                    "properties": {"color": prop},
                }
            ],
            "entities": [
                {
                    "entity_id": "e",
                    "category": "object",
                    "semantic_name": "paper_crane",
                    "color": selector,
                }
            ],
        }
    )
    tokens = [{"start": 0, "end": end}]
    led = Ledger(text, Names(assets), {"ud": {"tokens": tokens}})
    req = NS(instruction=text, route_hint=route, scene_context={}, asset_catalog=assets)
    with use_ledger(led), vocabulary49.activate():
        issue = attrs.verify_attributes(
            payload, req, {"e": ["x"]} if excluded else None
        )
    return issue, led


def test_compound_paint_owned_once():
    issue, led = exercise("刷蓝纸鹤。")
    assert issue is None
    assert led.color_claims == (ColorClaim("paint", "纸鹤", "蓝"),)
    assert led.attributed_operation == "update_properties"


@pytest.mark.parametrize(
    "source,kwargs",
    [
        ("刷蓝纸鹤。", {"prop": "green"}),
        ("刷蓝纸鹤。", {"route": "scene_query"}),
        ("刷蓝纸鹤。", {"excluded": True}),
        ("刷蓝纸鹤。", {"end": 1}),
        ("不要刷蓝纸鹤。", {"end": 4}),
        ("刷蓝纸鹤吗？", {}),
        ("刷蓝纸鹤，红色。", {}),
        ("刷蓝的纸鹤。", {}),
        ("刷蓝纸鹤和纸鹤。", {}),
        ("刷蓝纸鹤。", {"selector": "red"}),
    ],
)
def test_dropped_colors_conflicts_and_negations_are_still_rejected(source, kwargs):
    issue, led = exercise(source, **kwargs)
    assert issue in {UNBOUND, "task_understanding_attribute_conflict"}
    assert not led.color_claims
