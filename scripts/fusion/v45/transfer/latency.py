"""Single-client measurements with a loaded parser, actual HTTP embeddings and no gold input."""

import random
import time
from concurrent.futures import ThreadPoolExecutor

from protocol45 import compile_one, mock_clear
from shared45 import MODES, quant, read, rows, save

from transfer.paths import OUT
from transfer.replay import (
    CATEGORIES,
    RoleSlots,
    StanzaSlots,
    VerifiedSlots,
    observation,
)
from transfer.train import Branch, Heads

ROOT = OUT / "performance"


def benchmark():
    cases = [c for c in rows("eval") if c["category"] in CATEGORIES]
    stages = ("check0", "round1", "round2")
    base, extra = Heads(), Branch()
    engines = {
        n: cls() for n, cls in zip(stages, [StanzaSlots, RoleSlots, VerifiedSlots])
    }
    save(ROOT / "load.json", {k: v.load_ms for k, v in engines.items()})
    expected = {
        stage: {(a["mode"], a["id"]): a for a in read(OUT / stage / "eval.json")}
        for stage in stages
    }
    timing = []

    def trial(stage, m, c, repeat):
        vision = m != "sim_truth"
        planner = extra if stage == "round2" else base
        engine = engines[stage]
        engine.visual = vision
        obs = observation(c, m, stage == "round2")
        text = c["text"]
        arms = c["modes"][m]["arms"]
        receipt = mock_clear(obs, arms)
        before = time.perf_counter()
        gate = pool.submit(planner.probe, text, vision)
        payload = engine.fill(
            None,
            text,
            obs["objects"],
            arms,
            on_parsed=lambda: gate.result()["single"]["authorized"],
        )
        g = gate.result()["single"]
        t = time.perf_counter()
        task = g["authorized"]
        status = "gate"
        try:
            if task != "standard":
                preview = compile_one(task, payload, obs, arms, text, receipt)
                assert not (preview["dispatchable"] or preview["executed"])
                status = "proposal"
        except (ValueError, KeyError):
            status = "fallback"
        end = time.perf_counter()
        row = expected[stage][m, c["id"]]
        same = (
            status == row["status"]
            and task == row["task"]
            and (status == "gate" or payload == row["args"])
        )
        return {
            "stage": stage,
            "mode": m,
            "id": c["id"],
            "text": text,
            "repeat": repeat,
            "same": same,
            "status": status,
            "task": task,
            "args": payload,
            "embedding_ms": g["embedding_ms"],
            "head_ms": g["head_ms"],
            "parse_ms": engine.trace.get("parse_ms"),
            "compile_ms": (end - t) * 1000,
            "total_ms": (end - before) * 1000,
        }

    with ThreadPoolExecutor(1) as pool:
        for s in stages:
            for i in ("zh", "en"):
                trial(s, "sim_truth", next(c for c in cases if c["lang"] == i), -1)
        for rep in range(3):
            todo = [
                (s, m, c)
                for m in MODES
                for c in cases
                for s in (stages if rep == 0 else ["round2"])
            ]
            random.Random(4032 + rep).shuffle(todo)
            fn = ROOT / f"sample-{rep}.json"
            if fn.exists():
                rec = read(fn)
                if len(rec) != len(todo):
                    raise ValueError("partial latency sample")
            else:
                rec = []
                for s, m, c in todo:
                    rec.append(trial(s, m, c, rep))
                    if len(rec) % 150 == 0:
                        print("rep", rep, "rows", len(rec), "/", len(todo), flush=True)
                save(fn, rec)
            timing.extend(rec)
    for head in (base, extra):
        head.client.close()
    data = {}
    for s in stages:
        data[s] = {}
        for m in MODES:
            r = [x for x in timing if x["mode"] == m and x["stage"] == s]
            data[s][m] = {
                k: quant([q[k] for q in r])
                for k in (
                    "embedding_ms",
                    "head_ms",
                    "parse_ms",
                    "compile_ms",
                    "total_ms",
                )
            }
            data[s][m]["matched"] = sum(x["same"] for x in r)
            data[s][m]["accepted"] = quant(
                [x["total_ms"] for x in r if x["status"] == "proposal"]
            )
            print(s, m, data[s][m]["total_ms"], data[s][m]["matched"], flush=True)
    save(ROOT / "summary.json", data)
    save(ROOT / "mismatches.json", [q for q in timing if not q["same"]])


if __name__ == "__main__":
    benchmark()
