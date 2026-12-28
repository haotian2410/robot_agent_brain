"""Opt-in preview only. Keep the V4.5 feedback, idempotency and hand checks in OneTask.turn."""

from pathlib import Path
from time import time_ns

from graph_state import VisualGraph
from live45 import OneTask
from shared45 import digest, freeze

from transfer.lexical import VerifiedSlots
from transfer.paths import OUT
from transfer.photos import observe
from transfer.train import Branch


class TransferPreview(OneTask):
    def __init__(self, session, mode, arms=1, *, root=None, recognize=None):
        if (
            not session
            or mode not in ("sim_truth", "sim_vision", "real")
            or arms not in (1, 2)
        ):
            raise ValueError("invalid session configuration")
        root = Path(root or OUT / "runtime/preview").resolve()
        if not root.is_relative_to(OUT):
            raise ValueError("preview outside isolated run")
        self.dir = root / digest(session)[:20]
        self.mode, self.arms, self.classifier, self.model = (
            mode,
            arms,
            "single",
            "stanza",
        )
        self.graph = (
            None
            if mode == "sim_truth"
            else VisualGraph(self.dir / "world.json", session, mode, arms)
        )
        self.recognize = recognize or (
            lambda path, local: observe(
                path,
                self.dir / "observations" / digest([time_ns(), local]),
                local=local,
            )
        )
        freeze(
            self.dir / "mode.json",
            {
                "session": session,
                "mode": mode,
                "arms": arms,
                "experiment": "transfer-r2",
            },
        )
        self.engine = VerifiedSlots()
        self.engine.visual = mode != "sim_truth"
        self.heads = Branch()
