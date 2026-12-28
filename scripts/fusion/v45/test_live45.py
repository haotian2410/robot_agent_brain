"""Integration checks using frozen 27B observations, real CPU Stanza and local JEV.

Requires V4.5 R and the isolated embedding endpoint. All ephemeral preview output
is confined to a fresh temporary directory and removed after the suite.
"""

import os
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(
    os.environ.get("R") and "fusion-v45" in Path(os.environ["R"]).parts,
    "set R to a V4.5 artifact folder",
)
class LiveChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from graph_frames import frame_cache, photo
        from live45 import OneTask
        from shared45 import R, digest, read

        cls.factory = OneTask
        cls.tmp = tempfile.TemporaryDirectory(dir=R / "runtime")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.photo = staticmethod(photo)
        cls.digest = staticmethod(digest)
        cls.read = staticmethod(read)
        cls.calls = []

        def frozen(path, local):
            # No simulation object metadata, prior plan or sensor IDs are supplied.
            folder = frame_cache(R, path)
            if local:
                folder = R / "scene_memory/local" / folder.name
            obs = read(folder / "observation.json")
            if (
                obs["image_sha256"] != digest(Path(path).read_bytes())
                or obs["local"] != local
            ):
                raise AssertionError("stale evidence")
            cls.calls.append((obs["image_sha256"], local))
            return obs["objects"]

        cls.frozen = staticmethod(frozen)

    def runner(self, session, mode="sim_vision"):
        instance = self.factory(session, mode, recognize=self.frozen, root=self.root)
        self.addCleanup(instance.heads.client.close)
        return instance

    def assert_preview(self, runner, turn, skill):
        self.assertEqual(turn["status"], "preview", turn)
        self.assertFalse(turn["dispatchable"] or turn["executed"])
        folder = runner.dir / "turns" / self.digest(turn["request_id"])
        packet = self.read(folder / "commands.preview.json")
        self.assertFalse(packet["dispatchable"] or packet["executed"])
        self.assertEqual(len(packet["commands"]), 1)
        self.assertEqual(packet["commands"][0]["skill_name"], skill)
        self.assertEqual(packet["commands"], turn["preview"]["commands"])
        self.assertTrue(runner.engine.trace)
        self.assertEqual(len(list((folder / "raw").glob("*.json"))), 1)

    def test_sim_image_and_restart(self):
        runner = self.runner("sim")
        text = "把瓶子放到杯子左边"
        self.assertEqual(runner.turn(text, "no_frame")["reason"], "need_first_image")
        start = len(self.calls)
        image = self.photo("21")
        frame = runner.observe(image, 1, "S")
        oid = frame["observation_id"]
        with self.assertRaisesRegex(ValueError, "external_observation_forbidden"):
            runner.turn(text, "untrusted", obs=frame)
        self.assertEqual(
            runner.turn(text, "unverified")["reason"], "hands_not_confirmed_empty"
        )
        runner.graph.feedback("mock-empty", oid, "success", hands={"arm1": "empty"})
        before = runner.graph.snapshot()
        result = runner.turn(text, "sim-transfer")
        self.assert_preview(runner, result, "PickAndPlace")
        self.assertEqual(result["entities"], {"s": 2, "d": 1})
        params = result["preview"]["parameters"]
        self.assertEqual((params["s"], params["d"], params["r"]), (2, 1, "left"))
        after = runner.graph.snapshot()
        self.assertIn("sim-transfer", after["predictions"])
        for key in ("entities", "confirmed_hands", "frame", "receipts"):
            self.assertEqual(before[key], after[key])
        self.assertEqual(
            runner.turn(text, "sim-transfer")["fingerprint"], result["fingerprint"]
        )
        with self.assertRaisesRegex(ValueError, "request_id_conflict"):
            runner.turn("拿起瓶子", "sim-transfer")
        restored = self.runner("sim")
        self.assertEqual(restored.graph.snapshot(), after)
        second = restored.observe(image, 2, "S")
        self.assertEqual(len(self.calls) - start, 1)
        self.assertEqual(second["route"], "reuse")
        self.assertNotEqual(second["observation_id"], oid)
        self.assertEqual(second["objects"], frame["objects"])
        with self.assertRaisesRegex(ValueError, "unconfirmed_binding"):
            restored.graph.binding(2, oid)
        with self.assertRaisesRegex(ValueError, "stale_or_invalid_feedback"):
            restored.graph.feedback("stale", oid, "success", hands={"arm1": "empty"})
        with self.assertRaisesRegex(ValueError, "out_of_order_frame"):
            restored.observe(image, 1, "S")
        self.assertEqual(
            restored.turn(text, "pending", pending=True)["reason"], "context_required"
        )
        self.assertEqual(
            restored.turn(text, "context", continuation=True)["reason"],
            "context_required",
        )
        pickup = restored.turn("拿起杯子", "sim-pick")
        self.assert_preview(restored, pickup, "PickUp")
        self.assertEqual(pickup["entities"], {"s": 1})
        restored.graph.feedback(
            "sim-pick", second["observation_id"], "success", hands={"arm1": 1}
        )
        self.assertEqual(restored.turn(text, "occupied")["status"], "fallback")
        self.assertEqual(restored.graph.snapshot()["confirmed_hands"], {"arm1": 1})
        third = restored.observe(image, 3, "S")
        self.assertNotIn(1, [o["entity_id"] for o in third["objects"]])
        self.assertEqual(restored.turn(text, "after_conflict")["status"], "fallback")

    def test_real_photo_no_physical_feedback(self):
        runner = self.runner("real", "real")
        image = self.photo("R033_079")
        first = runner.observe(image, 1, "R")
        text = "Pick up the can"
        fake = {"observation_id": first["observation_id"], "hands": {"arm1": None}}
        self.assertEqual(
            runner.turn(text, "forged", hand_receipt=fake)["status"], "fallback"
        )
        runner.graph.feedback(
            "mock-empty", first["observation_id"], "success", hands={"arm1": "empty"}
        )
        result = runner.turn(text, "real-pick")
        self.assert_preview(runner, result, "PickUp")
        self.assertEqual(result["entities"], {"s": 1})
        self.assertEqual(runner.graph.snapshot()["confirmed_hands"], {"arm1": "empty"})
        runner.graph.feedback(
            "real-pick", first["observation_id"], "success", affected=[1]
        )
        self.assertEqual(
            runner.graph.snapshot()["confirmed_hands"], {"arm1": "unknown"}
        )
        self.assertEqual(runner.turn(text, "missing")["status"], "fallback")
        second = runner.observe(self.photo("R033_079", True), 2, "R")
        self.assertEqual(second["route"], "global")
        self.assertEqual(
            runner.turn(text, "unknown")["reason"], "hands_not_confirmed_empty"
        )
        self.assertFalse(
            (
                runner.dir / "turns" / self.digest("unknown") / "commands.preview.json"
            ).exists()
        )


if __name__ == "__main__":
    unittest.main()
