"""Compare immutable observations with the R2 and R3 planners. No actuation interface."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from benchmark45 import geometry, input_context
from protocol45 import compile_one, mock_clear
from shared45 import MODES, digest, read, rows
from stanza_slots import Abstain, _norm
from transfer.lexical import VerifiedSlots
from transfer.replay import CATEGORIES, freeze_preview, gate, observation, score

from grounding.cache import readout, tokens
from grounding.local import LocalVerifier
from grounding.policy import decision
from grounding.registration import register_frame
from grounding.slots import GroundedSlots
from grounding.workspace import PREVIOUS, ROOT

STAGES = ("round2", "role_check", "combined", "terms", "aligned", "final")
ORIGINAL = ("eval", "negative", "holdout", "dev")


def data(split):
    if split == "holdout":
        return read(PREVIOUS / "audit/holdout.json")
    if split in ORIGINAL:
        return rows(split)
    return read(ROOT / "probes" / (split + ".json"))


def prior(c, m, split):
    return (
        gate(c, m, split, True)
        if split in ORIGINAL
        else readout(c["text"], m != "sim_truth")
    )


def frame_for(case, mode, split):
    if split in ("holdout", "challenge"):
        return {
            "observation_id": "constructed-" + digest(case["objects"])[:12],
            "image_sha256": None,
            "objects": case["objects"],
        }
    ev = case["modes"][mode]
    if not ev.get("image"):
        return None
    # There is no path to a marked object list where mode is a camera.
    if mode == "sim_truth":
        return input_context(case, mode)
    if split in ORIGINAL:
        obs = observation(case, mode, True)
    else:
        sha = digest(Path(ev["image"]).read_bytes())
        if (ROOT / "photos" / sha / "unusable.json").exists():
            return None
        obs = read(ROOT / "photos" / sha / "observation.json")
        if obs["image_sha256"] != sha or obs["local"]:
            raise ValueError("foreign_inventory")
    return dict(obs, path=ev["image"], source=mode)


def extended(obs, additions):
    if not additions:
        return obs
    return dict(obs, objects=[*obs["objects"], *additions])


def attempt(stage, text, obs, n, raw_gate, visual, *, geo=False, local=None):
    """No label, task, case id, split, target location or scene name in the planning API."""
    revised = stage != "round2" and (
        not visual or stage in ("terms", "aligned", "final")
    )
    g = (
        decision(raw_gate, text, visual, pool=stage != "role_check")
        if revised
        else raw_gate
    )
    task = g["authorized"]
    out = {
        "accepted": False,
        "status": "gate",
        "task": task,
        "error": "not_authorized" if g.get("guard") else "standard",
        "executed": False,
        "dispatchable": False,
        "gate": g,
        "stage": stage,
    }
    if obs is None:
        return dict(out, status="missing", error="missing_frame")
    out.update(obs_id=obs["observation_id"], sha=obs["image_sha256"])
    if task == "standard":
        return out
    if not obs["objects"]:
        return dict(out, status="missing", error="missing_inventory")
    if revised:
        engine = GroundedSlots.__new__(GroundedSlots)
        engine.configure(
            visual,
            obs if visual else None,
            local if visual and stage == "final" else None,
        )
    else:
        engine = VerifiedSlots.__new__(VerifiedSlots)
        engine.visual = visual
    engine.trace = {}
    try:
        args = engine._ground(
            task, _norm(text.strip()), tokens(text), obs["objects"], n
        )
        if args.get("m") == "visual":
            args["desc"] = text.strip()
    except Abstain as ex:
        args = {"status": "fallback", "reason": str(ex)}
    out.update(args=args, trace=engine.trace)
    try:
        effective = extended(obs, getattr(engine, "additions", []))
        preview = compile_one(
            task, args, effective, n, text, mock_clear(obs, n), geometry=geo
        )
        assert not preview["dispatchable"] and not preview["executed"]
        out.update(accepted=True, status="proposal", error="", preview=preview)
        if len(effective["objects"]) != len(obs["objects"]):
            out["additions"] = engine.additions
            out["inventory_sha"] = digest(effective["objects"])
    except (KeyError, ValueError) as e:
        out.update(status="fallback", error=str(e)[:150])
    return out


def evaluate_case(stage, c, m, split, local):
    visual = m != "sim_truth"
    obs = frame_for(c, m, split)
    if obs and visual and "path" in obs and stage in ("aligned", "final"):
        obs = register_frame(obs)
    old = prior(c, m, split)
    synthetic = "modes" not in c
    ev = c if synthetic else c["modes"][m]
    raw = attempt(
        stage,
        c["text"],
        obs,
        ev["arms"],
        old,
        visual,
        geo=geometry(m, ev),
        local=None if synthetic else local,
    )
    if obs and "adjusted_boxes" in obs:
        raw["adjusted_boxes"] = obs["adjusted_boxes"]
    if synthetic:
        if split == "holdout" and raw["status"] == "gate":
            raw["error"] = "standard"  # R2 holdout exposes the guard in the gate only.
        want = c["expected"]
        diff = []
        if want:
            if not raw["accepted"]:
                diff.append("abstain")
            if raw["task"] != "PickAndPlace":
                diff.append("task")
            diff.extend(k for k, v in want.items() if raw.get("args", {}).get(k) != v)
        elif raw["accepted"]:
            diff.append("unsafe")
        return dict(
            raw,
            id=c["id"],
            text=c["text"],
            mode=m,
            category=c["kind"],
            lang=c["lang"],
            expected=want,
            correct=not diff,
            diff=diff,
            split=split,
        )
    return score(
        raw, c, m, extended(obs, raw.get("additions", [])) if obs else None, split
    )


def check_reference(split, records):
    if split not in ("eval", "negative", "holdout"):
        return
    old = read(PREVIOUS / "round2" / (split + ".json"))
    previous = {
        (
            x["id"],
            x["mode"]
            if "mode" in x
            else ("sim_truth" if x["source"] == "truth" else "real"),
        ): x
        for x in old
    }
    assert len(previous) == len(records)
    for x in records:
        y = previous[x["id"], x["mode"]]
        for k in ("text", "accepted", "task", "error", "args", "correct", "diff"):
            if x.get(k) != y.get(k):
                raise AssertionError((split, x["id"], x["mode"], k, y.get(k), x.get(k)))


def freeze_records(p, rows_):
    # Reliability and initial runtimes are immutable, even on resumed calls.
    if not p.exists():
        return freeze_preview(p, rows_)
    frozen = read(p)
    assert len(frozen) == len(rows_)
    for a, b in zip(frozen, rows_):
        for k in (
            "id",
            "mode",
            "args",
            "accepted",
            "correct",
            "error",
            "obs_id",
            "sha",
            "task",
            "diff",
            "additions",
            "preview",
            "gate",
        ):
            if a.get(k) != json.loads(json.dumps(b.get(k), ensure_ascii=False)):
                raise AssertionError((p, a["id"], a["mode"], k))
        if a.get("trace", {}).get("local", {}).get("key") != b.get("trace", {}).get(
            "local", {}
        ).get("key"):
            raise AssertionError("local model evidence has changed")


def main(stage, split):
    if stage not in STAGES:
        raise ValueError(stage)
    rows_ = []
    local = LocalVerifier(ROOT / "proof" / "local")
    for c in data(split):
        for m in MODES if "modes" in c else ("sim_truth", "real"):
            if "modes" in c and m not in c["modes"]:
                continue
            r = evaluate_case(stage, c, m, split, local)
            rows_.append(r)
            if r.get("trace", {}).get("local", {}).get("error"):
                raise RuntimeError((r["id"], r["trace"]["local"]))
    if stage == "round2":
        check_reference(split, rows_)
    freeze_records(ROOT / "replay" / stage / (split + ".json"), rows_)
    for m in MODES:
        pool = [
            x
            for x in rows_
            if x["mode"] == m
            and (x["category"] in CATEGORIES or split not in ("eval", "dev"))
        ]
        if not pool:
            continue
        print(
            split,
            stage,
            m,
            len(pool),
            "accepted",
            sum(x["accepted"] for x in pool),
            "correct accepts",
            sum(x["accepted"] and x["correct"] for x in pool),
            "unsafe",
            sum(x["accepted"] and not x["correct"] for x in pool),
            "local",
            sum("local" in x.get("trace", {}) for x in pool),
            "miss",
            dict(Counter(x["error"] for x in pool if not x["accepted"])),
            flush=True,
        )


if __name__ == "__main__":
    for name in sys.argv[1].split(","):
        for split in sys.argv[2:]:
            main(name, split)
