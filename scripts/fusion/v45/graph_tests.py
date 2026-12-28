"""State tests use synthetic, deterministic semantic fixtures, never counted as RGB results."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from graph_frames import photo
from graph_state import VisualGraph, match
from graph_vlm import read_photo


def item(kind="obj", bbox=(110, 160, 280, 320), color="blue", **kw):
    return dict(kind=kind, label=kind, color=color, bbox_2d=list(bbox), **kw)


class Tests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(dir=os.environ.get("V45_TEST_ROOT"))
        self.addCleanup(self.work.cleanup)
        self.path = Path(self.work.name) / "state.json"
        self.graph = VisualGraph(self.path, "A", "sim_vision")
        self.provider = Mock(
            return_value=[item(), item("ref", (520, 430, 600, 560), support="surface")]
        )
        self.first = self.graph.refresh(photo("21"), 1, "cam", self.provider)
        self.oid = self.first["observation_id"]

    def test_image_relations_revoked_on_feedback(self):
        axes = self.graph.snapshot()["frame"]["image_axes"]
        self.assertEqual([x[0] for x in axes["horizontal_centers"]], [1, 2])
        self.graph.feedback("grasp", self.oid, "success", hands={"arm1": 1})
        axes = self.graph.snapshot()["frame"]["image_axes"]
        self.assertTrue(
            all(1 not in [x[0] for x in entries] for entries in axes.values())
        )
        with self.assertRaisesRegex(ValueError, "state_changed_while_planning"):
            self.graph.predict("new", self.oid, {}, require_clear=True)

    def test_confirmed_separate(self):
        before = self.graph.snapshot()
        self.graph.predict(
            "cmd", self.oid, {"location": "elsewhere", "held": 1, "open": True}
        )
        now = self.graph.snapshot()
        for key in ("entities", "confirmed_hands", "frame"):
            self.assertEqual(before[key], now[key])
        self.assertEqual(now["confirmed_hands"], {"arm1": "unknown"})

    def test_local_id_and_restart(self):
        other = VisualGraph(self.path, "A", "sim_vision")
        frame = other.refresh(photo("21"), 2, "cam", self.provider)
        self.assertEqual(self.provider.call_count, 1)
        self.assertNotEqual(frame["observation_id"], self.oid)
        self.assertEqual(frame["objects"], self.first["objects"])
        with self.assertRaises(ValueError):
            self.graph.binding(1, self.oid)

    def test_feedback_status_without_hands_is_unknown(self):
        self.graph.feedback("x", self.oid, "success", affected=[1])
        self.assertIsNone(self.graph.snapshot()["entities"]["1"]["observation"])
        self.assertEqual(self.graph.snapshot()["confirmed_hands"], {"arm1": "unknown"})

    def test_unacknowledged(self):
        for status in ("failed", "missing"):
            self.graph.feedback(
                status, self.oid, status, affected=[1], hands={"arm1": 1}
            )
            self.assertEqual(
                self.graph.snapshot()["confirmed_hands"], {"arm1": "unknown"}
            )

    def test_hold_without_pixel(self):
        self.graph.feedback("pick", self.oid, "success", hands={"arm1": 1})
        s = self.graph.snapshot()
        self.assertEqual(s["confirmed_hands"]["arm1"], 1)
        self.assertIsNone(s["entities"]["1"]["observation"])
        with self.assertRaises(ValueError):
            self.graph.binding(1, self.oid)

    def test_placement_invalidates_pixel(self):
        self.graph.feedback(
            "put",
            self.oid,
            "success",
            locations={1: {"relation": "on", "target": 2}},
            hands={"arm1": "empty"},
        )
        s = self.graph.snapshot()
        self.assertEqual(s["entities"]["1"]["location"]["target"], 2)
        self.assertIsNone(s["entities"]["1"]["observation"])

    def test_feedback_idempotent_and_scoped(self):
        args = ("a", self.oid, "success")
        self.assertTrue(self.graph.feedback(*args, hands={"arm1": "empty"}))
        self.assertFalse(self.graph.feedback(*args, hands={"arm1": "empty"}))
        with self.assertRaises(ValueError):
            self.graph.feedback(*args, hands={"arm1": 1})
        with self.assertRaises(ValueError):
            self.graph.feedback("b", "foreign", "success")

    def test_unknown_identity(self):
        with self.assertRaises(ValueError):
            self.graph.feedback("pick", self.oid, "success", hands={"arm1": 300})

    def test_conflicting_feedback(self):
        before = self.graph.snapshot()
        with self.assertRaises(ValueError):
            self.graph.feedback(
                "pick",
                self.oid,
                "success",
                hands={"arm1": 1},
                locations={1: {"relation": "inside", "target": 2}},
            )
        self.assertEqual(self.graph.snapshot(), before)

    def test_viewpoint_change(self):
        frame = self.graph.refresh(photo("21"), 2, "newcam", self.provider)
        self.assertEqual(frame["route"], "global")
        self.assertFalse(frame["objects"])
        self.assertEqual(frame["unresolved"], 2)

    def test_scope(self):
        with self.assertRaises(ValueError):
            VisualGraph(self.path, "other", "sim_vision").snapshot()
        with self.assertRaises(ValueError):
            VisualGraph(self.path, "A", "real").snapshot()

    def test_stale_and_reset(self):
        with self.assertRaises(ValueError):
            self.graph.refresh(photo("21"), 1, "cam", self.provider)
        self.graph.reset()
        frame = self.graph.refresh(photo("21"), 2, "cam", self.provider)
        self.assertEqual([i["entity_id"] for i in frame["objects"]], [3, 4])

    def test_added_and_removed(self):
        self.graph.feedback("f", self.oid, "missing")
        self.provider.return_value = [item("new", (680, 720, 850, 989))]
        frame = self.graph.refresh(photo("21"), 2, "cam", self.provider)
        self.assertEqual(frame["objects"][0]["entity_id"], 3)
        self.assertIsNone(self.graph.snapshot()["entities"]["1"]["observation"])
        self.graph.feedback("f2", frame["observation_id"], "missing")
        self.provider.return_value = [item()]
        frame = self.graph.refresh(photo("21"), 3, "cam", self.provider)
        self.assertEqual(frame["objects"][0]["entity_id"], 1)

    def test_failed_refresh_delays_export_until_verified(self):
        with self.assertRaises(FileNotFoundError):
            self.graph.refresh(
                self.path.parent / "missing.png", 2, "cam", self.provider
            )
        with self.assertRaises(ValueError):
            self.graph.binding(1, self.oid)
        recovered = self.graph.refresh(photo("21"), 2, "cam", self.provider)
        self.assertEqual(self.graph.binding(1, recovered["observation_id"]), 1)

    def test_eligibility(self):
        self.assertFalse(self.graph.eligibility(self.oid)[0])
        self.graph.feedback("authorized", self.oid, "success", hands={"arm1": "empty"})
        self.assertTrue(self.graph.eligibility(self.oid)[0])
        self.assertFalse(self.graph.eligibility(self.oid, requires_history=True)[0])
        self.assertFalse(self.graph.eligibility(self.oid, pending_goal=True)[0])

    def test_color_conflict_cannot_invent_new_id(self):
        self.graph.feedback("f", self.oid, "missing")
        self.provider.return_value = [item(color="purple")]
        frame = self.graph.refresh(photo("21"), 2, "cam", self.provider)
        self.assertEqual(frame["objects"], [])
        self.assertEqual(frame["unresolved"], 1)
        self.assertEqual(self.graph.snapshot()["counter"], 2)

    def test_swap_same_color_no_forced_binding(self):
        # Two instances of the same kind both crossed a dirty area.
        image, _ = read_photo(photo("21"))
        boxes = [(120, 130, 240, 300), (500, 430, 700, 800)]
        rows = [item("same", box) for box in boxes]
        old = [
            dict(row, entity_id=i + 1, last_box=row["bbox_2d"], appearance=[99, 99, 99])
            for i, row in enumerate(rows)
        ]
        pairs = list(match(rows[::-1], old, image, True, set(), {1, 2}))
        self.assertTrue(all(eid is None and possible for _, eid, possible, _ in pairs))

    def test_mechanism_disagreement(self):
        self.graph.feedback(
            "open", self.oid, "success", affected=[1, 2], mechanisms={1: "open"}
        )
        self.provider.return_value = [item(open_state="closed")]
        frame = self.graph.refresh(photo("21"), 2, "cam", self.provider)
        s = self.graph.snapshot()
        self.assertEqual(s["entities"]["1"]["open_state"], "unknown")
        self.assertEqual(frame["unresolved"], 1)


if __name__ == "__main__":
    unittest.main()
