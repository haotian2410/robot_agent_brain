"""Isolated regression tests. No dispatch, production root or external services."""

import json
import os
import tempfile
from copy import deepcopy
from pathlib import Path

import pytest

if not all(os.getenv(v) for v in ("R", "T", "Q")):
    pytest.skip("R2 and R3 evidence directories required", allow_module_level=True)

from protocol45 import mock_clear
from shared45 import MODES, read
from stanza_slots import Abstain

from grounding.local import LocalVerifier, reconcile, validate_result
from grounding.names import index_frame, name_key
from grounding.policy import TRANSFER, combined, decision
from grounding.regions import crops
from grounding.registration import register_frame
from grounding.replay import ROOT, data, frame_for
from grounding.runner import GroundedPreview
from grounding.slots import GroundedSlots


def gate(**kw):
    g = {
        "task": "standard",
        "raw_task": TRANSFER,
        "domain": "robot_task",
        "margin": 0.11,
        "domain_margin": 0.45,
    }
    return g | kw


def test_margin_pool_is_bounded():
    assert combined(gate(), False)
    assert not combined(gate(), True)
    for kw in [
        {"raw_task": "Open"},
        {"domain": "scene_layout"},
        {"domain": "scene_edit"},
        {"margin": 0.05, "domain_margin": 1.2},
        {"domain_margin": 0.14, "margin": 1.1},
        {"margin": 0.06, "domain_margin": 0.16},
    ]:
        assert not combined(gate(**kw), False)


def test_no_second_affirmation(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("legacy affirmative permission requested")

    monkeypatch.setattr(
        "robot_agent_brain.models.fusion_router.protect_actions", denied
    )
    for visual in (True, False):
        assert (
            decision(gate(task=TRANSFER), "帮忙把勺子搁进碗里", visual)["authorized"]
            == TRANSFER
        )
    assert decision(gate(), "把铅笔放进笔桶", True)["authorized"] == "standard"
    assert (
        decision(gate(), "把铅笔放进笔桶", False, pool=False)["authorized"]
        == "standard"
    )


@pytest.mark.parametrize(
    "query",
    [
        "别把碗放到盒子里",
        "不要拿杯子放到盘子上",
        "不要用机械臂放置物品",
        "把尺子放到哪里？",
    ],
)
def test_negative_transfer_not_authorized(query):
    assert decision(gate(task=TRANSFER), query, False)["authorized"] == "standard"


def test_names_are_scoped_and_duplicate_safe():
    obs = [
        {"kind": "marker", "label": "记号笔", "id": 3, "aliases": ["杯子"]},
        {"kind": "cup", "label": "杯子", "id": 8},
        {"kind": "cup", "label": "水杯", "id": 11},
    ]
    pristine = deepcopy(obs)
    _, words = index_frame(obs)
    assert {i for i, group in words.items() if "杯子" in group} == {8, 11}
    assert name_key("马克笔") == name_key("记号笔")
    assert "水杯" not in words[3]
    assert obs == pristine
    assert name_key("tulip") != "flower"
    assert name_key("勺子") == name_key("spoon")
    _, override = index_frame(obs, {8: ["餐具"]})
    assert "餐具" in override[8]
    assert "餐具" not in index_frame(obs)[1][8]


def test_incompatible_visual_mix():
    with pytest.raises(ValueError):
        GroundedSlots.__new__(GroundedSlots).configure(False, {"objects": []})
    with pytest.raises(Abstain, match="registration_requires_rgb"):
        register_frame({"source": "sim_truth"})
    with pytest.raises(ValueError):
        GroundedPreview("x", "real", root=ROOT.parent)
    with pytest.raises(ValueError):
        LocalVerifier(ROOT.parent)
    with pytest.raises(Abstain, match="invalid_frame_inventory"):
        crops(None, [{"id": 1, "bbox_2d": [0, 0, 10, 10]}] * 2)


def sample():
    return frame_for(data("eval")[0], "real", "eval")


def hit(index=1):
    return {"index": index, "label": "勺子", "color": "white"}


def reply(matches=None):
    val = {"matches": matches or [], "unsure": []}
    return {
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(val)}}]
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"matches": [hit(1), hit(1)], "unsure": []},
        {"matches": [hit(2)], "unsure": [2]},
        {"matches": [hit(3)], "unsure": []},
        {"matches": [dict(hit(), label=" ")], "unsure": []},
    ],
)
def test_scoped_indices(bad):
    with pytest.raises(Abstain):
        validate_result(bad, 2)


def test_strict_review_and_new_candidates():
    source = [{"id": 23, "bbox_2d": [45, 78, 150, 209]}]
    row = {
        "term": "spoon",
        "regions": [
            {"id": 23, "box": source[0]["bbox_2d"]},
            {"id": None, "box": [345, 457, 466, 588]},
        ],
        "result": {"matches": [hit(), hit(2)], "unsure": []},
    }
    reviewed, new = reconcile(row, source, ["勺子"])
    assert set(reviewed) == {23, 24} and new[0]["id"] == 24 and len(source) == 1
    with pytest.raises(Abstain, match="candidate_moved"):
        reconcile(row, [{"id": 23, "bbox_2d": [10, 10, 70, 80]}], ["勺子"])
    for error, change in [
        (
            "conflicting_local_label",
            {"matches": [dict(hit(), label="瓶子")], "unsure": []},
        ),
        ("uncertain_local_competitor", {"matches": [hit()], "unsure": [2]}),
        ("no_local_match", {"matches": [], "unsure": []}),
    ]:
        with pytest.raises(Abstain, match=error):
            reconcile(dict(row, result=change), source, ["勺子"])


def test_local_provenance_and_cache():
    seen = []

    def call(payload):
        directive = json.loads(payload["messages"][1]["content"][0]["text"])
        assert set(directive) == {"noun", "names", "count"}
        seen.append(directive["noun"])
        return reply()

    with tempfile.TemporaryDirectory(dir=ROOT / "runtime") as folder:
        frame = sample()
        check = LocalVerifier(folder, call=call)
        initial = deepcopy(frame)
        for iteration in range(2):
            trace = {}
            check.verify(frame, "spoon", trace)
            assert trace["local"]["cache"] == bool(iteration)
        assert frame == initial
        for key, value in (
            ("camera_id", "alternate"),
            ("observation_id", "different"),
            ("source", "sim_vision"),
        ):
            check.verify(dict(frame, **{key: value}), "spoon", {})
        other = deepcopy(frame)
        other["objects"][0]["bbox_2d"][0] += 1
        check.verify(other, "spoon", {})
        check.verify(frame, "cup", {})
        assert len(seen) == 6
        with pytest.raises(Abstain, match="stale_rgb"):
            check.verify(dict(frame, image_sha256="bad"), "spoon", {})
        with pytest.raises(Abstain, match="visual_scope_required"):
            check.verify(dict(frame, source="sim_truth"), "cup", {})


def test_live_image_change_while_verifying():
    with tempfile.TemporaryDirectory(dir=ROOT / "runtime") as folder:
        frame = sample()
        photo = Path(folder) / "frame.jpg"
        photo.write_bytes(Path(frame["path"]).read_bytes())

        def call(_request):
            photo.write_bytes(b"expired")
            return reply()

        check = LocalVerifier(folder, call=call)
        with pytest.raises(Abstain, match="image_changed_while_verifying"):
            check.verify(dict(frame, path=str(photo)), "spoon", {})
        assert not list(Path(folder).rglob("verified.json"))


@pytest.mark.parametrize("mode", MODES)
def test_runner_isolation_and_retry(mode):
    if os.getenv("TRANSFER_ENDPOINT") != "8150":
        pytest.skip("isolated embedding instance disabled")
    c = data("eval")[0]
    obs = frame_for(c, mode, "eval")
    n = c["modes"][mode]["arms"]

    def no_call(_payload):
        pytest.fail("no need to verify an unambiguous ordinary task")

    with (
        tempfile.TemporaryDirectory(dir=ROOT / "runtime") as folder,
        GroundedPreview(
            "session",
            mode,
            n,
            root=folder,
            recognize=lambda p, l: obs["objects"],
            verify_call=no_call,
        ) as client,
    ):
        args = {}
        text = c["text"]
        assert client.turn(text, "wait", pending=True)["reason"] == "context_required"
        if mode == "sim_truth":
            assert client.turn(text, "a", obs=obs)["reason"] == "hands_unverified"
            args.update(obs=obs, hand_receipt=mock_clear(obs, n))
        else:
            with pytest.raises(ValueError, match="external_observation_forbidden"):
                client.turn(text, "leak", obs=obs)
            assert client.turn(text, "b")["reason"] == "need_first_image"
            frame = client.observe(obs["path"], 1, "test")
            assert client.turn(text, "c")["reason"] == "hands_not_confirmed_empty"
            client.graph.feedback(
                "test",
                frame["observation_id"],
                "success",
                hands={f"arm{i + 1}": "empty" for i in range(n)},
            )
            old = client.graph.snapshot()
        first = client.turn(text, "work", **args)
        assert (
            first["status"] == "preview"
            and not first["executed"]
            and not first["dispatchable"]
        )
        assert first["fingerprint"] == client.turn(text, "work", **args)["fingerprint"]
        with pytest.raises(ValueError, match="request_id_conflict"):
            client.turn(text + "X", "work", **args)
        if mode != "sim_truth":
            new = client.graph.snapshot()
            assert old["entities"] == new["entities"] and old["frame"] == new["frame"]
            client.graph.feedback("work", frame["observation_id"], "missing")
            assert client.turn(text, "other")["status"] == "fallback"
        assert not list(Path(folder).rglob("commands.json"))


def test_replay_no_hidden_commands():
    for sp in (
        "eval",
        "negative",
        "sim",
        "blind",
        "real",
        "holdout",
        "challenge",
        "absence",
    ):
        for r in read(ROOT / "replay/final" / (sp + ".json")):
            assert not (r["executed"] or r["dispatchable"])
            if r["accepted"]:
                assert not r["preview"]["dispatchable"] and not r["preview"]["executed"]
                assert r["preview"]["observation_id"] == r["obs_id"]
                assert len(r["preview"]["commands"]) == 1
            if r["mode"] == "sim_truth":
                assert "local" not in r.get("trace", {})
            if sp in {"challenge", "holdout"} and r["expected"] is None:
                assert not r["accepted"]


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("depth", ["front", "behind"])
def test_visual_region_keeps_orthogonal_constraints(side, depth):
    from grounding.names import composed_region

    for pair in ([side, depth], [depth, side]):
        assert composed_region(["on", *pair], "visual", [])
        assert composed_region(["inside", *pair], "visual", [])
        with pytest.raises(Abstain, match="conflicting_spatial_roles"):
            composed_region(pair, "relation", [])


def test_region_never_unifies_alternatives_or_opposites():
    from types import SimpleNamespace

    from grounding.names import composed_region

    for items in (
        ["left", "right"],
        ["front", "behind"],
        ["near", "left"],
        ["front", "left", "behind"],
    ):
        with pytest.raises(Abstain, match="conflicting_spatial_roles"):
            composed_region(items, "visual", [])
    for key, dep in (
        ("or", "dep"),
        ("或", "dep"),
        ("左侧", "conj"),
        ("either", "advmod"),
    ):
        word = SimpleNamespace(key=key, dep=dep, pos="ADV")
        with pytest.raises(Abstain, match="multiple_spatial_choices"):
            composed_region(["left", "front"], "visual", [word])
    assert not composed_region(["on", "left"], "relation", [])


@pytest.mark.parametrize("dep", ["compound", "amod"])
def test_region_scope_needs_dependent_support_and_visual_placement(dep):
    from stanza_slots import Token

    from grounding.names import check_anchor, region_scope

    phrase = "rear corner of panel"
    words = [
        Token(0, 4, "rear", 1, "ADJ", dep, 2, "rear"),
        Token(5, 11, "corner", 2, "NOUN", "obl", 0, "corner"),
        Token(12, 14, "of", 3, "ADP", "case", 4, "of"),
        Token(15, 20, "panel", 4, "NOUN", "nmod", 2, "panel"),
    ]
    selected, anchor = region_scope(words)
    assert selected == words[:1] and anchor == words[-1]
    trace = {"mentions": ["panel"], "destination_index": 0}
    with pytest.raises(Abstain, match="ambiguous_region_anchor"):
        check_anchor(phrase, trace, {"m": "relation"}, selected, anchor)
    check_anchor(phrase, trace, {"m": "visual"}, selected, anchor)
    assert trace["region_modifiers"] == ["behind"]
    assert region_scope(words[:2]) == ([], None)
    with pytest.raises(Abstain, match="ambiguous_region_anchor"):
        check_anchor(
            phrase, dict(trace, mentions=["corner"]), {"m": "visual"}, selected, anchor
        )


def test_transfer_modifiers_by_attachment():
    from grounding.modifier_probes import scenarios

    engine = GroundedSlots()
    for text, specs, source, target in scenarios():
        rows = [{"kind": k, "id": i, "label": k, "bbox_2d": box} for i, k, box in specs]
        out = engine.configure(True).fill(TRANSFER, text, rows, 1)
        if source is None:
            assert out.get("reason") == "ambiguous_instance", (text, out)
        else:
            assert (out["s"], out["d"]) == (source, target), (text, out)
            if len(rows) == 3:
                assert out["m"] == "visual" and out["desc"] == text
            else:
                assert out["m"] == "relation" and "desc" not in out
