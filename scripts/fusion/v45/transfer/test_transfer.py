"""Read-only replay fixtures. Run only against the isolated V4.5 endpoints."""

import os
import tempfile
from pathlib import Path

import pytest

if not os.getenv("T") or not os.getenv("R"):
    pytest.skip("set R and T for transfer experiment", allow_module_level=True)
from protocol45 import mock_clear
from shared45 import MODES, digest, read, rows

from transfer.dev import trial
from transfer.lexical import VerifiedSlots
from transfer.paths import OUT
from transfer.replay import CATEGORIES, observation
from transfer.runner import TransferPreview


@pytest.fixture(scope="module")
def engine():
    return VerifiedSlots()


@pytest.mark.parametrize("v", [True, False])
def test_independent_syntax(engine, v):
    engine.visual = v
    assert all(q["ok"] for q in trial(engine))


@pytest.mark.parametrize("mode", MODES)
def test_admission_and_receipts(mode):
    if os.getenv("TRANSFER_ENDPOINT") != "8150":
        pytest.skip("isolated endpoint off")
    c = rows("eval")[0]
    obs = observation(c, mode, True)
    n = c["modes"][mode]["arms"]
    image = c["modes"][mode]["image"]
    assert digest(Path(image).read_bytes()) == obs["image_sha256"]

    def replay_frame(path, local):
        assert not local and digest(Path(path).read_bytes()) == obs["image_sha256"]
        return obs["objects"]

    with tempfile.TemporaryDirectory(dir=OUT / "runtime") as tmp:
        with TransferPreview("a", mode, n, root=tmp, recognize=replay_frame) as p:
            text = c["text"]
            assert p.turn(text, "later", pending=True)["reason"] == "context_required"
            data = {}
            if mode == "sim_truth":
                data["obs"] = obs
                assert p.turn(text, "noreceipt", **data)["reason"] == "hands_unverified"
                data["hand_receipt"] = mock_clear(obs, n)
            else:
                assert p.turn(text, "needframe")["reason"] == "need_first_image"
                with pytest.raises(ValueError, match="external_observation_forbidden"):
                    p.turn(text, "leak", obs=obs)
                frame = p.observe(image, 1, "fixture")
                assert (
                    p.turn(text, "noreceipt")["reason"] == "hands_not_confirmed_empty"
                )
                p.graph.feedback(
                    "empty",
                    frame["observation_id"],
                    "success",
                    hands={f"arm{i + 1}": "empty" for i in range(n)},
                )
                initial = p.graph.snapshot()
            result = p.turn(text, "call", **data)
            assert result["status"] == "preview", result
            assert result["executed"] == result["dispatchable"] == False
            assert p.turn(text, "call", **data)["fingerprint"] == result["fingerprint"]
            assert len(result["preview"]["commands"]) == 1
            assert result["preview"]["commands"][0]["skill_name"] == "PickAndPlace"
            with pytest.raises(ValueError, match="request_id_conflict"):
                p.turn("Pick up the object", "call", **data)
            if mode != "sim_truth":
                assert (
                    p.graph.snapshot()["confirmed_hands"] == initial["confirmed_hands"]
                )
                assert p.graph.snapshot()["frame"] == initial["frame"]
                assert len(p.graph.snapshot()["predictions"]) == 1
        if mode != "sim_truth":
            with TransferPreview(
                "a", mode, n, root=tmp, recognize=replay_frame
            ) as copy:
                assert (
                    copy.graph.snapshot()["frame"]["image_sha256"]
                    == obs["image_sha256"]
                )
                assert copy.observe(image, 2, "fixture")["route"] == "reuse"


def test_no_cross_mode_input():
    for c in rows("eval")[:5]:
        for m in ("real", "sim_vision"):
            before = observation(c, m, True)
            c["modes"][m]["objects"] = [{"id": 9999, "label": "unknown-truth-only"}]
            c["modes"][m]["expected"] = None
            assert before == observation(c, m, True)
            assert "unknown-truth-only" not in str(before)


def test_proposal_alignment():
    for run in ["check0", "round1", "round2"]:
        data = read(OUT / run / "eval.json")
        assert (
            len({(q["id"], q["mode"]) for q in data if q["category"] in CATEGORIES})
            == 300
        )
        for r in data:
            assert not (r["dispatchable"] or r["executed"])
            if not r["accepted"]:
                continue
            assert r["gate"]["authorized"] == r["task"]
            assert r["obs_id"] == r["preview"]["observation_id"]
            assert len(r["preview"]["commands"]) == 1
        assert not any(q["accepted"] for q in read(OUT / run / "negative.json"))
        assert not any(
            q["accepted"] and not q["correct"] for q in read(OUT / run / "holdout.json")
        )


def test_no_preconfirmed_or_stale_near():
    for key, val in read(OUT / "near/index.json").items():
        if val["method"] == "geometry":
            assert "/sim_truth/" in key
            continue
        record = read(OUT / "near" / val["key"] / "manifest.json")
        assert not (record["dispatchable"] or record["executed"])
        assert 1 <= len(record["calls"]) <= 2
        if record["valid"]:
            assert (
                record["place"]["placement_2d"]["observation_id"]
                == record["observation_id"]
            )


def test_replay_matches_json_locations_and_rejects_changed_state(tmp_path):
    from transfer.replay import freeze_preview

    dest = tmp_path / "output.json"
    record = [{"predicted": {"locations": {7: ("inside", 13)}}}]
    freeze_preview(dest, record)
    first = dest.read_bytes()
    freeze_preview(dest, record)
    with pytest.raises(ValueError, match="frozen inputs differ"):
        freeze_preview(dest, [{"predicted": {"locations": {7: ("inside", 8)}}}])
    assert dest.read_bytes() == first
