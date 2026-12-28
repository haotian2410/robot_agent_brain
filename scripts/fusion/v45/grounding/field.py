"""Serial preview-only integration under real JEV, Stanza, VLM and graph gates.

The starting inventory is frozen, a new session is made per instruction. No ground-truth
camera annotation is passed into the graph. The shared CPU parser is initialized once.
This is deliberately separate from semantic-only timing and from the scored ablation.
"""

import random
import sys
import time
from collections import Counter
from copy import copy
from pathlib import Path

import cv2
from graph_state import VisualGraph
from live45 import OneTask
from protocol45 import grade, mock_clear
from shared45 import digest, freeze, quant, read
from transfer.lexical import VerifiedSlots
from transfer.train import Branch

from grounding.replay import CATEGORIES, ROOT, data, frame_for
from grounding.runner import GroundedPreview, _BoundSlots

HERE = ROOT / "runtime/field"
RESULT = ROOT / "comparison/field"
ORDERS = ("round2", "final")


class Candidate(GroundedPreview):
    """Single worker, serial requests. Never share bindings or session evidence."""

    parser = None

    def _load_slots(self):
        return copy(self.parser)


class Before(OneTask):
    """The same R2 runner initialization with an isolated output directory."""

    parser = None

    def __init__(self, session, mode, arms, *, root, recognize):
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
        self.recognize = recognize
        freeze(
            self.dir / "mode.json",
            {
                "session": session,
                "mode": mode,
                "arms": arms,
                "experiment": "comparison-r2",
            },
        )
        self.engine = copy(self.parser)
        self.engine.visual = mode != "sim_truth"
        self.heads = Branch()


def probe(variant, sp, c, m, source):
    session = f"{sp}-{m}-{c['id']}"
    root = HERE / variant
    saved = RESULT / variant / (session + ".json")
    if saved.is_file():
        return read(saved)
    spec = c["modes"][m]
    n = spec["arms"]
    base = {
        "id": c["id"],
        "mode": m,
        "stage": variant,
        "split": sp,
        "text": c["text"],
        "accepted": False,
        "correct": False,
        "executed": False,
        "dispatchable": False,
        "reason": "no_observation",
        "ms": None,
        "local": None,
        "point_ms": None,
    }
    if not source:
        freeze(saved, base)
        return base

    def recognize(path, local):
        assert (
            not local
            and m != "sim_truth"
            and digest(Path(path).read_bytes()) == source["image_sha256"]
        )
        return source["objects"]

    # Incomplete prior sessions have no valid wall-clock measurement. Preserve partial
    # evidence for diagnostics and start under a fresh name rather than time idempotency.
    while (root / digest(session)[:20]).exists():
        session += "-retry"
    clazz = Candidate if variant == "final" else Before
    with clazz(session, m, n, root=root, recognize=recognize) as client:
        opts = {}
        if m == "sim_truth":
            view = dict(source, path=spec["image"])
            opts = {
                "obs": view,
                "hand_receipt": mock_clear(view, n),
                "scene_path": spec.get("scene_path"),
            }
        else:
            frame = client.observe(spec["image"], 1, source["camera_id"])
            client.graph.feedback(
                "initial",
                frame["observation_id"],
                "success",
                hands={f"arm{j + 1}": "empty" for j in range(n)},
            )
            before = client.graph.snapshot()
            view = before["frame"]
        start = time.perf_counter()
        result = client.turn(c["text"], session, **opts)
        took = 1000 * (time.perf_counter() - start)
        assert not result["dispatchable"] and not result["executed"]
        # A retry can only replay this exact result and cannot mutate confirmed state.
        cached = client.turn(c["text"], session, **opts)
        assert cached["status"] == result["status"] and cached.get(
            "fingerprint"
        ) == result.get("fingerprint")
        if client.graph:
            after = client.graph.snapshot()
            for field in ("confirmed_hands", "entities", "frame"):
                assert before[field] == after[field]
            if variant == "final":
                view = client.last_view
        dest = client.dir / "turns" / digest(session)
        raw = read(dest / "raw/stanza.json")
        trial = raw["params"]
        ready = result["status"] == "preview"
        assert ready == (dest / "commands.preview.json").exists()
        if ready:
            assert len(result["preview"]["commands"]) == 1
            diff, decoded = grade(
                c, m, view, trial, result["preview"]["plan"]["skills"][0]["skill"]
            )
            if c["task"] == "standard":
                diff = ["absent_object"]
        else:
            decoded, diff = {}, ["fallback"]
        point = None
        if (dest / "point/manifest.json").is_file():
            point = read(dest / "point/manifest.json")
            assert not point["dispatchable"] and not point["executed"]
            assert not point.get("technical"), point["technical"]
            assert point["observation_id"] == view["observation_id"]
            if ready:
                assert point["valid"]
        roi = raw["trace"].get("local", {})
        assert not roi.get("error")
        base.update(
            ms=took,
            reason=result.get("reason", ""),
            accepted=ready,
            correct=ready and not diff,
            decoded=decoded,
            diff=diff,
            args=trial,
            proof=str(dest),
            local=roi,
            point_ms=sum(t["ms"] for t in point["calls"]) if point else None,
        )
        freeze(saved, base)
        return base


def main():
    cv2.setNumThreads(1)
    rng = random.Random(882311)
    pool = []
    extra = sys.argv[1:] == ["--external"]
    for sp in ("external",) if extra else ("eval", "sim", "real", "blind", "absence"):
        for c in data(sp):
            if sp == "eval" and c["category"] not in CATEGORIES:
                continue
            for m in c["modes"]:
                pool.append((sp, c, m))
    rng.shuffle(pool)
    Before.parser = VerifiedSlots()
    Candidate.parser = _BoundSlots()
    for engine in (Before.parser, Candidate.parser):
        for s in ("Bind the two arguments.", "执行单任务。"):
            engine.parse(s)
    results = []
    for i, (sp, c, m) in enumerate(pool):
        source = frame_for(c, m, sp)
        for variant in rng.sample(ORDERS, 2):
            entry = probe(variant, sp, c, m, source)
            results.append(entry)
        if i % 25 == 0:
            print(i + 1, len(pool), flush=True)
    freeze(
        ROOT / ("comparison/field-extra.json" if extra else "comparison/field.json"),
        results,
    )
    for k in ORDERS:
        for m in ("sim_truth", "sim_vision", "real"):
            a = [r for r in results if r["stage"] == k and r["mode"] == m]
            print(
                k,
                m,
                Counter((r["split"], r["accepted"], r["correct"]) for r in a),
                quant([r["ms"] for r in a if r["ms"]]),
            )


if __name__ == "__main__":
    main()
