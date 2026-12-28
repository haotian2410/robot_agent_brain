"""Opt-in single-task preview. No server registration, execution API or production files."""

import fcntl
from pathlib import Path
from time import time_ns

from graph_state import VisualGraph
from live45 import OneTask
from shared45 import digest, freeze
from stanza_slots import Abstain
from transfer.photos import observe

from grounding.local import LocalVerifier
from grounding.policy import GroundedBranch
from grounding.registration import register_frame
from grounding.slots import GroundedSlots
from grounding.workspace import ROOT


class _ViewGraph(VisualGraph):
    """Keep the graph's original evidence. Corrected boxes are only a read view."""

    view = None

    def snapshot(self):
        state = super().snapshot()
        if self.view is not None and state.get("frame"):
            frame = state["frame"]
            if (
                frame["observation_id"] != self.view["observation_id"]
                or frame["image_sha256"] != self.view["image_sha256"]
            ):
                raise ValueError("frame_changed_during_binding")
            state = dict(state, frame=self.view)
        return state

    def predict(self, *args, **kwargs):
        if (
            self.view is not None
            and digest(Path(self.view["path"]).read_bytes())
            != self.view["image_sha256"]
        ):
            raise ValueError("stale_rgb")
        return super().predict(*args, **kwargs)


class _BoundSlots(GroundedSlots):
    def _ground(self, *args, **kwargs):
        out = super()._ground(*args, **kwargs)
        # Never assign a stable entity from a crop match alone. Require the
        # ordinary observer to reconcile any completely new local detection.
        if self.additions:
            raise Abstain("refresh_new_entity")
        return out


class GroundedPreview(OneTask):
    """Inherits V4.5 hands, predictions, per-version binding and request checks."""

    experiment = "grounding-r3"
    branch = GroundedBranch

    def __init__(
        self, session, mode, arms=1, *, root=None, recognize=None, verify_call=None
    ):
        if (
            not session
            or mode not in ("sim_truth", "sim_vision", "real")
            or type(arms) is not int
            or arms not in (1, 2)
        ):
            raise ValueError("invalid_preview_configuration")
        runtime = (ROOT / "runtime").resolve()
        root = Path(root or runtime / "grounded").resolve()
        if not root.is_relative_to(runtime):
            raise ValueError("outside_isolated_runtime")
        self.dir = root / digest(session)[:20]
        self.mode, self.arms, self.classifier, self.model = (
            mode,
            arms,
            "single",
            "stanza",
        )
        freeze(
            self.dir / "mode.json",
            {
                "session": session,
                "mode": mode,
                "arms": arms,
                "experiment": self.experiment,
            },
        )
        self.graph = (
            None
            if mode == "sim_truth"
            else _ViewGraph(self.dir / "world.json", session, mode, arms)
        )
        self.recognize = recognize or (
            lambda path, local: observe(
                path,
                self.dir / "observations" / digest([time_ns(), local]),
                local=local,
            )
        )
        self.verifier = (
            None
            if not self.graph
            else LocalVerifier(self.dir / "roi", call=verify_call)
        )
        self.engine = self._load_slots()
        self.heads = self.branch()
        self.last_view = None

    def _load_slots(self):
        return _BoundSlots()

    def turn(
        self,
        text,
        request_id,
        *,
        obs=None,
        scene_path=None,
        pending=False,
        continuation=False,
        hand_receipt=None,
    ):
        if self.graph and (
            obs is not None or scene_path is not None or hand_receipt is not None
        ):
            raise ValueError("external_observation_forbidden")
        with (self.dir / "turn.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if self.graph and not (pending or continuation):
                    frame = self.graph.snapshot().get("frame")
                    if frame and self.graph.eligibility(frame["observation_id"])[0]:
                        if (
                            digest(Path(frame["path"]).read_bytes())
                            != frame["image_sha256"]
                        ):
                            raise ValueError("image_changed")
                        if (
                            not self.last_view
                            or self.last_view["observation_id"]
                            != frame["observation_id"]
                            or self.last_view["image_sha256"] != frame["image_sha256"]
                        ):
                            self.last_view = register_frame(frame)
                        self.graph.view = self.last_view
                self.engine.configure(
                    self.graph is not None,
                    self.graph.view if self.graph else None,
                    self.verifier,
                )
                return super().turn(
                    text,
                    request_id,
                    obs=obs,
                    scene_path=scene_path,
                    pending=pending,
                    continuation=continuation,
                    hand_receipt=hand_receipt,
                )
            except (OSError, Abstain, ValueError) as ex:
                if (
                    isinstance(ex, ValueError)
                    and not isinstance(ex, Abstain)
                    and str(ex)
                    not in (
                        "image_changed",
                        "frame_changed_during_binding",
                        "stale_rgb",
                    )
                ):
                    raise
                return {
                    "status": "fallback",
                    "reason": str(ex),
                    "mode": self.mode,
                    "request_id": request_id,
                    "executed": False,
                    "dispatchable": False,
                }
            finally:
                if self.graph:
                    self.graph.view = None
