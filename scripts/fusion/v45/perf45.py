"""Separate single-client measurements, not batch latency or a replacement for the full stack."""

import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from benchmark45 import fill, input_context
from heads45 import Heads
from params45 import Generator
from protocol45 import compile_one, grade, mock_clear
from shared45 import MODES, R, freeze, quant, read, rows, save

ROOT = R / "performance"


def elapsed(t):
    return 1000 * (time.perf_counter() - t)


def main(name):
    start = time.perf_counter()
    if name == "stanza":
        from stanza_slots import Abstain, StanzaSlots, _norm

        engine = StanzaSlots()
    else:
        engine = Generator(
            name, read(R / f"prompt_comparison/{name}/selected.json")["version"]
        )
    h = Heads()
    load_ms = elapsed(start)
    chosen = []
    for r in rows("eval"):
        if r["category"] not in {c["category"] for c in chosen}:
            chosen.append(r)
    freeze(ROOT / "sample.json", [x["id"] for x in chosen])
    data = []
    with ThreadPoolExecutor(1) as pool:
        for repeat in range(3):
            for m in MODES:
                for c in chosen:
                    ev = c["modes"][m]
                    arms = ev["arms"]
                    obs = input_context(c, m)
                    t = time.perf_counter()
                    future = pool.submit(h.probe, c["text"], m != "sim_truth")
                    row = {
                        "model": name,
                        "id": c["id"],
                        "mode": m,
                        "repeat": repeat,
                        "accepted": False,
                        "correct": False,
                        "calls": 0,
                    }
                    payload = None
                    if name == "stanza":
                        engine.trace = {}
                        phrase = _norm(c["text"].strip())
                        try:
                            tokens = engine.parse(phrase)
                        except Abstain:
                            tokens = None
                        row["parse_ms"] = elapsed(t)
                    g = future.result()["single"]
                    task = g["authorized"]
                    row.update(task=task, jev_ms=g["embedding_ms"] + g["head_ms"])
                    if task != "standard":
                        before = time.perf_counter()
                        if name == "stanza":
                            try:
                                if not tokens:
                                    raise Abstain("invalid_syntax")
                                payload = engine._ground(
                                    task, phrase, tokens, obs["objects"], arms
                                )
                                if payload.get("m") == "visual":
                                    payload["desc"] = c["text"].strip()
                            except Abstain as e:
                                row["error"] = str(e)
                        else:
                            request = fill(
                                engine,
                                name,
                                task,
                                c,
                                obs,
                                arms,
                                ROOT / name / str(repeat) / m,
                                True,
                            )
                            row.update(
                                calls=1,
                                tokens=request.get("response", {}).get("usage", {}),
                                raw=request["key"],
                            )
                            payload = request.get("params")
                            if "error" in request:
                                row["error"] = request["error"]
                        row.update(fill_ms=elapsed(before), params=payload)
                        if payload:
                            try:
                                preview = compile_one(
                                    task,
                                    payload,
                                    obs,
                                    arms,
                                    c["text"],
                                    mock_clear(obs, arms),
                                )
                                row.update(
                                    accepted=True, point=preview["requires_point"]
                                )
                            except ValueError as e:
                                row["error"] = str(e)[:100]
                    row["wall_ms"] = elapsed(t)
                    if row["accepted"]:
                        row["correct"] = not grade(c, m, obs, payload, task)[0]
                    data.append(row)
            print(name, repeat, len(data), flush=True)
            save(ROOT / f"{name}.json", {"load_ms": load_ms, "data": data})
    group = defaultdict(list)
    for x in data:
        group[(x["mode"], x["id"])].append(x)
    stable = sum(
        len({str([q["task"], q.get("params"), q["correct"]]) for q in v}) == 1
        for v in group.values()
    )
    warm = [r for r in data if r["task"] != "standard" and r["repeat"] > 0]
    summary = {
        "stable": stable,
        "n_groups": len(group),
        "first_ms": data[0]["wall_ms"],
        "load_ms": load_ms,
        "warm": quant([x["wall_ms"] for x in warm]),
        "correct": quant([x["wall_ms"] for x in warm if x["correct"]]),
        "jev": quant([x["jev_ms"] for x in warm]),
        "fill": quant([x.get("fill_ms", 0) for x in warm]),
        "parse": quant([x["parse_ms"] for x in warm if "parse_ms" in x]),
    }
    save(ROOT / f"{name}-summary.json", summary)
    print(summary)


if __name__ == "__main__":
    for name in sys.argv[1:]:
        main(name)
