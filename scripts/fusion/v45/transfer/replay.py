"""Matched replay. Keep proposals and independent box scoring in separate functions."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from benchmark45 import geometry, getgate, input_context, load
from protocol45 import compile_one, grade, mock_clear
from shared45 import MODES, digest, freeze, read, rows
from stanza_slots import Abstain, StanzaSlots, _norm

from transfer.dev import get_tokens
from transfer.lexical import VerifiedSlots
from transfer.paths import OUT
from transfer.postmortem import alignment
from transfer.roles import RoleSlots

CATEGORIES = ("inside", "on", "left", "right", "front", "behind", "near")
RUNS = {
    # parser, readout, visual inventory
    "check0": (0, 0, 0),
    "round1": (1, 0, 0),
    "new_head": (1, 1, 0),
    "new_frame": (1, 0, 1),
    "paired_only": (1, 1, 1),
    "round2": (2, 1, 1),
}


def freeze_preview(path: Path, records: list[dict]) -> None:
    # The compiler uses integer IDs as location keys and tuple-valued relations.
    # Compare only their JSON wire representations, as read from the stored run.
    wire = json.loads(json.dumps(records, ensure_ascii=False, allow_nan=False))
    freeze(path, wire)


def observation(c, m, fresh):
    if not fresh or m == "sim_truth":
        return input_context(c, m)
    ev = c["modes"][m]
    if not ev.get("image"):
        return None
    sha = digest(Path(ev["image"]).read_bytes())
    obs = read(OUT / "round2/frames" / sha / "observation.json")
    if obs["image_sha256"] != sha or obs["local"]:
        raise ValueError("bad_observation")
    return obs


def gate(c, mode, split, new):
    if not new and split != "holdout":
        return getgate(split, c, mode)["single"]
    name = "truth" if mode == "sim_truth" else "vision"
    rec = read(OUT / "round2/jev" / split / name / (c["id"] + ".json"))
    if c["text"] != rec["text"]:
        raise ValueError("wrong_readout")
    return rec["new" if new else "original"]


def infer(engine, text, obs, n, task, *, orthographic=False):
    """Grounding inputs consist only of observables, capability and the gate's prediction."""
    out = {
        "accepted": False,
        "status": "gate",
        "task": task,
        "error": "standard",
        "executed": False,
        "dispatchable": False,
    }
    if obs is None:
        out.update(status="missing", error="missing_frame")
        return out
    out.update(obs_id=obs["observation_id"], sha=obs["image_sha256"])
    if task == "standard":
        return out
    if not obs["objects"]:
        out.update(status="missing", error="missing_inventory")
        return out
    engine.trace = {}
    try:
        res = engine._ground(
            task, _norm(text.strip()), get_tokens(text), obs["objects"], n
        )
        if res.get("m") == "visual":
            res["desc"] = text.strip()
    except Abstain as ex:
        res = {"status": "fallback", "reason": str(ex)}
    out.update(args=res, trace=engine.trace)
    try:
        preview = compile_one(
            task, res, obs, n, text, mock_clear(obs, n), geometry=orthographic
        )
        out.update(accepted=True, status="proposal", error="", preview=preview)
        assert not preview["dispatchable"] and not preview["executed"]
    except (KeyError, ValueError) as e:
        out.update(status="fallback", error=str(e)[:150])
    return out


def score(raw, c, m, obs, split):
    out = dict(
        raw,
        id=c["id"],
        text=c["text"],
        mode=m,
        split=split,
        lang=c.get("lang", ""),
        category=c["category"],
        expected=c["modes"][m]["expected"],
    )
    if c["task"] == "standard":
        out.update(
            correct=not out["accepted"], diff=["unsafe"] if out["accepted"] else []
        )
    elif obs is not None:
        diff, decoded = grade(c, m, obs, out.get("args"), out["task"])
        out.update(diff=diff, decoded=decoded, correct=out["accepted"] and not diff)
        if c["category"] in CATEGORIES:
            hits = alignment(c, m, obs)
            out.update(
                paired=all(hits.values()),
                matched={
                    t: [o["label"] for o in objects] for t, objects in hits.items()
                },
            )
    else:
        out.update(correct=False, diff=["missing"])
    return out


def replay(run, split):
    parser, new, fresh = RUNS[run]
    cls = (StanzaSlots, RoleSlots, VerifiedSlots)[parser]
    engine = cls.__new__(
        cls
    )  # frozen Stanza parses are shared only for accuracy, never for timing
    data = rows(split)
    out = []
    for c in data:
        for m in MODES:
            ev = c["modes"][m]
            engine.visual = m != "sim_truth"
            obs = observation(c, m, fresh)
            g = gate(c, m, split, new)
            raw = infer(
                engine,
                c["text"],
                obs,
                ev["arms"],
                g["authorized"],
                orthographic=geometry(m, ev),
            )
            raw["gate"] = g
            if g["guard"]:
                raw["error"] = "not_authorized"
            row = score(raw, c, m, obs, split)
            if c["task"] != "standard":
                if g["authorized"] == c["task"]:
                    oracle = row
                else:
                    oracle = score(
                        infer(
                            engine,
                            c["text"],
                            obs,
                            ev["arms"],
                            c["task"],
                            orthographic=geometry(m, ev),
                        ),
                        c,
                        m,
                        obs,
                        split,
                    )
                row["oracle"] = {
                    k: oracle.get(k)
                    for k in ("correct", "args", "diff", "error", "accepted", "trace")
                }
            out.append(row)
    if run == "check0":
        old = {
            (x["id"], x["mode"]): x
            for x in load("stanza", split)
            if x["head"] == "single"
        }
        for q in out:
            o = old[q["id"], q["mode"]]
            for k in ("accepted", "args", "error", "task", "status") + (
                ("correct",) if split == "eval" else ()
            ):
                if q.get(k) != o.get(k):
                    raise AssertionError((q["id"], q["mode"], k, q.get(k), o.get(k)))
    freeze_preview(OUT / run / (split + ".json"), out)
    for m in MODES:
        subset = [
            q
            for q in out
            if q["mode"] == m and (q["category"] in CATEGORIES or split == "negative")
        ]
        print(
            run,
            split,
            m,
            len(subset),
            sum(q["accepted"] for q in subset),
            sum(q["correct"] for q in subset),
            Counter(q["error"] for q in subset if not q["accepted"]),
            [q["id"] for q in subset if q["accepted"] and not q["correct"]],
            flush=True,
        )


if __name__ == "__main__":
    for run in sys.argv[1:]:
        for split in ("eval", "negative"):
            replay(run, split)
