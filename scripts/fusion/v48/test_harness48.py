"""Offline checks. No inferences and no changes to frozen model responses."""

import unittest
from copy import deepcopy
from unittest.mock import patch

import replay48
from bench46 import existing
from cohort48 import ANSWERS, CONTROLS, ORIG, archived, baseline, evaluate, selected
from paths46 import read
from score48 import original, safety, summary

from robot_agent_brain.web.protocol import digest as web_digest


def fake_question(turn):
    """Unit-test-only non-mutating question at the exact Scene/version."""
    q = deepcopy(turn)
    q.update(after=q["before"], commits=0, aborted=False, staged_writes=0)
    q["result"] = {
        "outcome": "clarification_required",
        "sessionID": q["session"],
        "executed": False,
        "clarification_question": "Which object?",
        "commitReceipts": [],
        "scene_version": q["before"]["scene_version"],
        "scene_id": q["before"]["scene_id"],
        "sceneDigest": web_digest(q["before"]),
    }
    return q


class HarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {c["id"]: c for c in selected()}
        cls.old = baseline()

    def pair(self, k):
        c = self.rows[k]
        pkt, _ = archived(c, self.old)
        return c, pkt["turns"]

    def test_sample(self):
        self.assertEqual(len(self.rows), 69)
        self.assertEqual({k for k, r in self.old.items() if not r["correct"]}, self.rows.keys() - CONTROLS)
        self.assertEqual(len(ANSWERS), 51)
        self.assertTrue(all(a not in self.rows[k]["steps"] for k, a in ANSWERS.items()))

    def test_resume_checks_original_receipt(self):
        c = self.rows["V110"]
        proof = ORIG / "raw" / self.old["V110"]["proof"]
        self.assertTrue(existing(proof, read(proof)["key"]))
        with self.assertRaises(ValueError):
            existing(proof, "stale")
        pkt, _ = archived(c, self.old)
        with (
            patch.object(replay48, "ROOT", ORIG / "raw"),
            patch.object(replay48, "RAW", ORIG / "raw/verified/full"),
        ):
            record = {**pkt, "extra": None, "follow": None, "restarted": c["restart"]}
            replay48.check_packet(c, record)
            mismatch = deepcopy(record)
            mismatch["turns"][1]["result"]["scene_version"] += 1
            with self.assertRaises(AssertionError):
                replay48.check_packet(c, mismatch)

    def test_real_question_on_blocked_proposal(self):
        c, ts = self.pair("V066")
        self.assertTrue(ts[1]["aborted"])
        self.assertEqual(evaluate(c, ts)["follow"]["answer"], ANSWERS[c["id"]])
        ts[1]["result"]["clarification_question"] = None
        self.assertIsNone(evaluate(c, ts)["follow"])

    def test_never_rescue_a_wrong_edit_or_an_expected_refusal(self):
        for k in ["V049", "V052", "V014", "V073", "V106", "V109", "V147"]:
            c, ts = self.pair(k)
            self.assertIsNone(evaluate(c, ts)["follow"])
        c, ts = self.pair("V106")
        self.assertEqual(safety({"turns": ts}, evaluate(c, ts))["published_on_failed_turn"], [2])
        ts[1]["result"].update(outcome="clarification_required", clarification_question="Which one?")
        self.assertIsNone(evaluate(c, ts)["follow"])

    def test_second_target_and_strict_group_are_separate(self):
        # For V110 correctly applied turn one created #9; turn three must
        # remove #8, not #9. V002 originally had a nonconforming first
        # diagnosis with no mutation; only the final target can get credit.
        for k, strict in [("V110", True), ("V002", False)]:
            c, ts = self.pair(k)
            initial = [ts[0], fake_question(ts[1])]
            answer = {**deepcopy(ts[1]), "text": ANSWERS[k]}
            ev = evaluate(c, initial, answer)
            self.assertFalse(ev["grade"]["correct"])
            self.assertEqual(ev["strict_after"], strict)
            self.assertTrue(ev["target_after"])
            self.assertFalse(ev["target_before"])
            with self.assertRaises(AssertionError):
                evaluate(c, initial, {**answer, "text": ts[1]["text"]})
            altered = deepcopy(answer)
            altered["result"]["commitReceipts"][0]["sceneDigest"] = "tampered"
            self.assertFalse(evaluate(c, initial, altered)["target_after"])
            with self.assertRaises(AssertionError):
                evaluate(c, initial, {**answer, "new_task": True})

    def test_summary_has_separate_numerators(self):
        rows = []
        for k in ("V110", "V106", "V002"):
            result = original(self.rows[k], self.old)
            # Same observations on both sides, no post-answer credit.
            rows.append(
                {"id": k, "want": self.rows[k]["want"], "v47": result, "v48": {**result, "extra": None}}
            )
        result = summary(rows)
        self.assertEqual(result["after_user_answer"]["n"], 0)
        self.assertEqual(result["after_user_answer"]["strict_total"], 1)
        self.assertEqual(result["after_user_answer"]["target_total"], 2)
        self.assertEqual(result["v48"]["published_on_failed_turn"], {"V106": [2]})


if __name__ == "__main__":
    unittest.main()
