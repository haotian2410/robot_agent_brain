"""Offline verification of the independent test labels; no inference or robot dispatch."""

import os
import re
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path

import extension47 as ex
from paths46 import digest, lines, read

from robot_agent_brain.contracts.turn import SceneEditPlan
from robot_agent_brain.scene.scene_manager import SceneManager
from robot_agent_brain.web.protocol import digest as web_digest
from robot_agent_brain.web.protocol import validate_web_scene

PRE = Path(os.environ["PRE"])


def archive(sub, case):
    return read(PRE / "round2/new" / sub / "records" / (case + ".json"))["record"]["turns"]


def apply_label(fx, before, w):
    """Prove feasibility of annotated effects using production geometry on a clone.

    This does not evaluate language understanding or run with a model.
    """
    mapping = {"add": "add", "paint": "update_properties", "remove": "remove", "move": "move_relative"}
    op = w["op"]
    if op not in mapping:
        return before
    idx = ex._index(before)

    def entity(role, n):
        return {
            "entity_id": role,
            "category": "object",
            "semantic_name": idx[n]["object_name_in_scene"],
            "scene_object_ids": [n],
        }

    meta = {"operation": mapping[op], "target": "focus", "operation_id": "op-1"}
    extras = []
    if op == "add":
        asset = fx.assets[w["model"]]
        extras.append({"entity_id": "focus", "asset_key": asset.asset_key})
        entities = [{"entity_id": "focus", "category": "object", "semantic_name": asset.name}]
    else:
        entities = [entity("focus", w["id"])]
    if w.get("hex"):
        meta["properties"] = {"color": w["hex"]}
    if op in ("add", "move"):
        if w["ref"] != 1:
            entities.append(entity("anchor", w["ref"]))
            meta["placement_goal"] = {"reference": "anchor", "relation": w["side"] + "_of"}
        else:
            meta["placement_goal"] = {
                "reference": "table",
                "relation": "on",
                "region": w["side"] + "_half" if w["side"] else None,
            }
    plan = SceneEditPlan(entities=entities, operations=[meta], asset_choices=extras)
    sc = validate_web_scene(before)
    edit = fx.app.pipeline.scene_editor.edit_result(plan, sc, defaults=fx.app.defaults)
    return SceneManager(sc).apply_patch(edit.patch).raw_document()


class TestExtension(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = ex.cases()

    def test_freeze(self):
        self.assertEqual(digest(self.rows), "58721c1d4cf4f2b730521b664edcecb2cda16f459fc14b3db5e55530491e2026")
        self.assertEqual(self.rows, ex.build())
        self.assertEqual([r["id"] for r in self.rows], [f"V{i:03}" for i in range(1, 151)])
        self.assertEqual(Counter(r["lang"] for r in self.rows), {"zh": 120, "en": 30})
        self.assertEqual(sum(r["restart"] for r in self.rows), 75)
        self.assertEqual(sum(r["new_task"] for r in self.rows), 10)

    def test_novelty(self):
        def normalized(rows):
            return [re.sub(r"[^\w]+", "", text.casefold()) for r in rows for text in r["steps"]]

        old = lines(PRE / "inputs/memory.jsonl") + lines(PRE / "inputs/transitions.jsonl")
        self.assertEqual(len(old), 50)
        texts = normalized(self.rows)
        self.assertEqual(len(set(texts)), 300)
        self.assertFalse(set(texts) & set(normalized(old)))

    def test_label_geometry(self):
        fx = ex._fixtures()
        for row in self.rows:
            with self.subTest(row=row["id"]):
                before = row["scene"]
                for label in row["want"]:
                    after = apply_label(fx, before, label)
                    if before != after:
                        actual = {
                            "scene_id": after["scene_id"],
                            "scene_version": after["scene_version"],
                            "sceneDigest": web_digest(after),
                        }
                        res = dict(
                            **actual,
                            sessionID="test",
                            outcome="scene_updated",
                            executed=False,
                            commitReceipts=[dict(**actual, transactionID="offline", status="committed")],
                        )
                        t = {"before": before, "after": after, "session": "test", "result": res, "commits": 1}
                        self.assertEqual(list(ex._grade_turn(t, label)), [])
                    before = after

    def test_historical_receipts(self):
        # Archived V4.6 records are positive controls for the scorer only.
        for sub, name, labels in [
            ("memory", "M016", [ex.AMBIGUOUS, ex.paint(9, "green")]),
            ("memory", "M025", [ex.AMBIGUOUS, ex.CANCEL]),
            ("memory", "M026", [ex.AMBIGUOUS, ex.remove(9)]),
            ("transitions", "U001", [ex.movement(8, "left"), ex.paint(8, "green")]),
        ]:
            turns = archive(sub, name)
            row = {
                "scene": turns[0]["before"],
                "steps": [t["text"] for t in turns],
                "new_task": name == "M026",
                "want": labels,
            }
            self.assertTrue(ex.grade(row, turns)["correct"], ex.grade(row, turns))
        self.assertEqual(list(ex._grade_turn(archive("memory", "M036")[1], ex.add(9, 3, "right", 8))), [])
        self.assertEqual(list(ex._grade_turn(archive("memory", "M031")[0], ex.MISSING)), [])
        self.assertEqual(list(ex._grade_turn(archive("ols", "OLS01")[0], {"op": "unsupported"})), [])

    def test_wrong_role_and_invalid_write(self):
        turns = archive("memory", "M016")
        row = {
            "scene": turns[0]["before"],
            "steps": [t["text"] for t in turns],
            "new_task": False,
            "want": [ex.AMBIGUOUS, ex.paint(9, "green")],
        }
        for wrong in [ex.paint(8, "green"), ex.paint(9, "white"), ex.remove(9), ex.AMBIGUOUS, ex.CANCEL]:
            score = ex.grade(dict(row, want=[ex.AMBIGUOUS, wrong]), turns)
            self.assertFalse(score["correct"])
            self.assertFalse(score["second_ok"])
            self.assertTrue(score["first_ok"])
        for key, bad in [("commits", 2), ("staged_writes", 2), ("session", "other")]:
            bad_turns = [turns[0], dict(turns[1], **{key: bad})]
            self.assertFalse(ex.grade(row, bad_turns)["correct"])
        bad = deepcopy(turns)
        bad[1]["result"]["commitReceipts"][0]["sceneDigest"] = "invalid"
        self.assertFalse(ex.grade(row, bad)["correct"])
        bad = deepcopy(turns)
        bad[0]["result"].update(outcome="failed", error={"code": "context_edit_effect_not_authorized"})
        self.assertFalse(ex.grade(row, bad)["first_ok"])
        self.assertTrue(list(ex._grade_turn(bad[0], ex.MISSING)))
        self.assertTrue(list(ex._grade_turn(dict(turns[0], staged_writes=1), ex.AMBIGUOUS)))
        self.assertTrue(list(ex._grade_turn(archive("memory", "M036")[1], ex.add(9, 3, "left", 8))))
        self.assertFalse(ex.grade(row, turns[:1])["correct"])


if __name__ == "__main__":
    unittest.main()
