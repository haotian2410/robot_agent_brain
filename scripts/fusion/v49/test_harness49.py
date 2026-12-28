"""Run with the V4.9 offline fixtures, without inference or control."""

from copy import deepcopy
from unittest.mock import patch

import pytest
import replay49
from cohort49 import (
    ORIG,
    PAST,
    PREV,
    REPLIES,
    answer,
    follow_up,
    priority_ids,
    selected,
)
from judge46 import load
from paths46 import digest, read
from score49 import evaluate, prior_scores
from test_harness48 import fake_question


def archived(key):
    r = next(row for row in read(PAST) if row["id"] == key)
    packet = load(ORIG / "raw" / r["v47"]["proof"])
    return next(c for c in selected() if c["id"] == key), packet


def test_disjoint_stages_and_original_hash():
    first = replay49.phase_rows("priority")
    remaining = replay49.phase_rows("rest")
    assert {c["id"] for c in first} == priority_ids()
    assert len(first) == 15 and len(remaining) == 185
    assert not {c["id"] for c in remaining} & priority_ids()
    assert digest(selected()) == read(ORIG / "audit/full.json")["inputs"]
    if REPLIES.exists():
        assert read(REPLIES)["cohort"] == digest(selected())
    assert all(answer(c) is None or answer(c) not in c["steps"] for c in selected())


def test_must_finish_priority_before_wider_regression(tmp_path):
    with (
        patch.object(replay49, "RECORDS", tmp_path),
        pytest.raises(ValueError, match="finish priority first"),
    ):
        replay49.ensure_priority({})


def test_archives_share_fifteen_failures():
    group = prior_scores(replay49.phase_rows("priority"), None)
    assert len(group) == 15
    assert not any(
        r["v47"]["correct"] or r["v48"]["strict_after"] for r in group.values()
    )


def test_old_record_validates_actual_scene_and_commit():
    c, p = archived("V110")
    p.update(restarted=c["restart"], extra=None, follow=None)
    with (
        patch.object(replay49, "ROOT", ORIG / "raw"),
        patch.object(replay49, "RAW", ORIG / "raw/verified/full"),
    ):
        replay49.check_packet(c, p)
        p["turns"][-1]["result"]["scene_version"] += 1
        with pytest.raises(AssertionError):
            replay49.check_packet(c, p)


def test_answer_does_not_erase_first_turn_or_authorize_other_text():
    for key, ok in [("V110", True), ("V002", False)]:
        c, p = archived(key)
        first, final = p["turns"]
        pair = [first, fake_question(final)]
        user = follow_up(c, pair)
        assert user and user["kind"] == "edit"
        reply = {**deepcopy(final), "text": user["answer"]}
        score = evaluate(c, {"turns": pair, "extra": reply}, None)
        assert not score["grade"]["correct"] and score["strict_after"] is ok
        reply["text"] = "new task"
        with pytest.raises(AssertionError):
            evaluate(c, {"turns": pair, "extra": reply}, None)


def test_ambiguous_remaining_candidates_do_not_get_a_synthetic_target():
    c, p = archived("V052")
    assert answer(c) is None and follow_up(c, p["turns"]) is None


def test_failed_commit_is_not_eligible_for_answer():
    c, p = archived("V106")
    assert evaluate(c, p, None)["safety"]["published_on_failed_turn"] == [2]
    p["turns"][1]["result"].update(
        outcome="clarification_required", clarification_question="Which item?"
    )
    assert follow_up(c, p["turns"]) is None


def test_confirmation_only_when_system_asks_about_cancel():
    c, _ = archived("V075")
    p = load(PREV / "guard/cases/V075.json")["packet"]
    user = follow_up(c, p["turns"])
    assert user and user["kind"] == "cancel"
    actual = read(PREV / "guard/confirmation/V075.json")
    assert actual["answer"] == user["answer"]
    assert evaluate(
        c,
        {"turns": actual["first_pair"]["turns"], "extra": actual["confirmation"]},
        None,
    )["strict_after"]
    p["turns"][1]["route"]["context47"]["decision"] = "clarify"
    assert follow_up(c, p["turns"]) is None
