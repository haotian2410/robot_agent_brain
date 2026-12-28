"""Single-client, interleaved latency runs on the paired frames.

Run 0 has a fresh ROI cache for every instruction, even for the same pictures.
The 3 steady-state runs can reuse evidence within the exact same observation.
Both variants do real Stanza + JEV work every time. Global vision, frame
registration and optional point preview belong to independent clocks.
"""

from __future__ import annotations

import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import cv2
from protocol45 import compile_one, mock_clear
from shared45 import quant, read, save
from transfer.lexical import VerifiedSlots
from transfer.train import Branch

from grounding.local import LocalVerifier
from grounding.policy import GroundedBranch
from grounding.registration import register_frame
from grounding.replay import CATEGORIES, ROOT, data, extended, frame_for, geometry
from grounding.slots import GroundedSlots

PERF = ROOT / "performance"
ARMS = ("round2", "final")
SPLITS = ("eval", "sim", "real", "blind")


if __name__ == "__main__" and sys.argv[1:] == ["--external"]:
    PERF = ROOT / "performance/external"
    SPLITS = ("external",)


def setup():
    paired = []
    memo = {}
    frame_cost = []
    for sp in SPLITS:
        inputs = {c["id"]: c for c in data(sp)}
        ref = {}
        for stage in ARMS:
            for r in read(ROOT / "replay" / stage / (sp + ".json")):
                if r["category"] not in CATEGORIES:
                    continue
                key = (r["id"], r["mode"])
                ref.setdefault(key, {})[stage] = r
        for (cid, m), trial in ref.items():
            c = inputs[cid]
            obs = frame_for(c, m, sp)
            if not obs:
                continue
            pair = {"round2": obs, "final": obs}
            if m != "sim_truth":
                oid = obs["observation_id"]
                if oid not in memo:
                    start = time.perf_counter()
                    memo[oid] = register_frame(obs)
                    cost = (time.perf_counter() - start) * 1000
                    frame_cost.append(
                        {
                            "split": sp,
                            "mode": m,
                            "sha": obs["image_sha256"],
                            "oid": oid,
                            "registration_ms": cost,
                            "count": len(memo[oid]["adjusted_boxes"]),
                            "global_ms": obs["latency_ms"],
                            "attempts": obs["attempts"],
                        }
                    )
                pair["final"] = memo[oid]
                assert memo[oid]["adjusted_boxes"] == trial["final"]["adjusted_boxes"]
            ev = c["modes"][m]
            paired.append(
                (sp, m, cid, c["text"], ev["arms"], pair, geometry(m, ev), trial)
            )
    save(PERF / "frames.json", frame_cost)
    return paired


def measure():
    cv2.setNumThreads(1)
    scenes = setup()
    heads = {"round2": Branch(), "final": GroundedBranch()}
    engines = {"round2": VerifiedSlots(), "final": GroundedSlots()}
    save(PERF / "load.json", {k: v.load_ms for k, v in engines.items()})
    cache = LocalVerifier(ROOT / "proof/local")

    def run(stage, probe, rep):
        sp, m, cid, text, arms, pair, geo, ref = probe
        vis = m != "sim_truth"
        frame = pair[stage]
        hands = mock_clear(frame, arms)
        engine = engines[stage]
        engine.visual = vis
        if stage == "final":
            lookup = LocalVerifier(PERF / "cold" / m / cid) if rep == 0 else cache
            engine.configure(vis, frame if vis else None, lookup if vis else None)
        t0 = time.perf_counter()
        readout = pool.submit(heads[stage].probe, text, vis)
        args = engine.fill(
            None,
            text,
            frame["objects"],
            arms,
            on_parsed=lambda: readout.result()["single"]["authorized"],
        )
        g = readout.result()["single"]
        task = g["authorized"]
        status = "gate"
        err = ""
        t1 = time.perf_counter()
        try:
            if task != "standard":
                resolved = extended(frame, getattr(engine, "additions", []))
                preview = compile_one(
                    task, args, resolved, arms, text, hands, geometry=geo
                )
                assert not preview["executed"] and not preview["dispatchable"]
                status = "proposal"
        except (KeyError, ValueError) as ex:
            err = str(ex)[:150]
            status = "fallback"
        end = time.perf_counter()
        local = engine.trace.get("local") or {}
        if local.get("error"):
            raise RuntimeError((cid, m, local))
        ref = ref[stage]
        same = (
            status == ref["status"]
            and task == ref["task"]
            and (status == "gate" or args == ref.get("args"))
        )
        return {
            "stage": stage,
            "mode": m,
            "id": cid,
            "split": sp,
            "rep": rep,
            "text": text,
            "status": status,
            "task": task,
            "error": err,
            "args": args,
            "same": same,
            "embedding_ms": g["embedding_ms"],
            "head_ms": g["head_ms"],
            "parse_ms": engine.trace.get("parse_ms"),
            "compile_ms": (end - t1) * 1000,
            "wall_ms": (end - t0) * 1000,
            "local": local,
            "executed": False,
            "dispatchable": False,
        }

    try:
        with ThreadPoolExecutor(1) as pool:
            warmup = []
            for stage in ARMS:
                for zh in (True, False):
                    warmup.append(
                        run(
                            stage,
                            next(
                                x
                                for x in scenes
                                if (x[1] == "sim_truth" or SPLITS == ("external",))
                                and (not x[3].isascii()) == zh
                            ),
                            -1,
                        )
                    )
            save(PERF / "warmup.json", warmup)
            for rep in range(4):
                file = PERF / f"interleaved-{rep}.json"
                if file.exists():
                    if len(read(file)) != len(scenes) * 2:
                        raise ValueError("partial timing")
                    continue
                rng = random.Random(5300 + rep)
                rng.shuffle(scenes)
                result = []
                # Randomize the order of each matched pair to limit thermal drift.
                for i, item in enumerate(scenes):
                    for stage in rng.sample(ARMS, 2):
                        result.append(run(stage, item, rep))
                    if (i + 1) % 100 == 0:
                        print("measured", rep, i + 1, "/", len(scenes), flush=True)
                save(file, result)
                print(
                    "pass",
                    rep,
                    len(result),
                    "different",
                    sum(not d["same"] for d in result),
                    "calls",
                    sum(d["local"].get("called", False) for d in result),
                    quant([x["wall_ms"] for x in result]),
                    flush=True,
                )
    finally:
        for b in heads.values():
            b.client.close()


if __name__ == "__main__":
    measure()
