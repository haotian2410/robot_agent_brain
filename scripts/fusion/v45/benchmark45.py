"""No dispatch. Score only after immutable proposals, using the same observations for each filler."""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from params45 import P_VERSIONS, Generator
from protocol45 import compile_one, grade, mock_clear, observation
from shared45 import HEADS, MODES, R, digest, freeze, read, rows, save

ROOT = R / "single_task"


def selection(model, stage=None):
    stage = stage or ("typed" if model == "4b" else "symmetric")
    if model == "stanza":
        return "CPU"
    d = read(R / f"prompt_comparison/{model}/{stage}/trial30.json")
    choices = {v: sum(not r["diff"] for r in d if r["prompt"] == v) for v in P_VERSIONS}
    v = max(choices, key=choices.get)
    from pathlib import Path

    manifest = R / f"prompt_comparison/{model}/selected.json"
    if manifest.exists():
        record = read(manifest)
        if (record["stage"], record["correct"], record["version"]) != (
            stage,
            choices,
            v,
        ):
            raise RuntimeError("frozen selection changed")
        # Rebuild actual payloads. A formatting change or a new adapter for the
        # other model should not invalidate unchanged requests.
        engine = Generator(model, v)
        try:
            cases = {c["id"]: c for c in rows("dev")}
            selected = [x for x in d if x["prompt"] == v]
            if len(selected) != len(cases):
                raise RuntimeError("partial validation set")
            for x in selected:
                c = cases[x["id"]]
                ev = c["modes"]["sim_truth"]
                body = engine.request(c["task"], c["text"], ev["objects"], ev["arms"])
                if (
                    digest(body) != x["key"]
                    or read(manifest.parent / stage / "raw" / (x["key"] + ".json"))[
                        "request"
                    ]
                    != body
                ):
                    raise RuntimeError("frozen prompt mismatch")
        finally:
            engine.client.close()
        return v
    freeze(
        manifest,
        {
            "stage": stage,
            "correct": choices,
            "version": v,
            "files": {
                f: digest((Path(__file__).parent / f).read_bytes())
                for f in ["params45.py", "compact45.py", "typed45.py"]
            },
        },
    )
    return v


def getgate(split, c, mode):
    rec = read(
        R
        / "classification"
        / split
        / ("truth" if mode == "sim_truth" else "vision")
        / (c["id"] + ".json")
    )
    if rec["text"] != c["text"]:
        raise RuntimeError("stale gate")
    return rec["heads"]


def input_context(case, mode):
    ev = case["modes"][mode]
    if not ev.get("image"):
        return None
    return observation(mode, ev)


def make_filler(model):
    if model == "stanza":
        from stanza_slots import StanzaSlots

        s = StanzaSlots()
        save(R / "stanza/last_initialization.json", s.load_ms)
        return s
    return Generator(model, selection(model))


def fill(engine, model, task, c, obs, n, folder, fresh=False):
    if model != "stanza":
        return engine.run(task, c["text"], obs["objects"], n, folder, fresh=fresh)
    t = time.perf_counter()
    params = engine.fill(task, c["text"], obs["objects"], n)
    ms = 1000 * (time.perf_counter() - t)
    trace = engine.trace
    data = {"params": params, "trace": trace, "ms": ms}
    sig = digest([task, c["text"], obs["objects"], n])
    save(folder / (sig + ".json"), dict(data, key=sig))
    return dict(data, key=sig)


def initialize_row(c, m, model, head, task, split):
    return {
        "id": c["id"],
        "mode": m,
        "model": model,
        "head": head,
        "task": task,
        "split": split,
        "status": "abstain",
        "error": "",
        "accepted": False,
        "correct": False,
        "executed": False,
        "dispatchable": False,
    }


def geometry(mode, ev):
    return mode == "sim_truth" and ev.get("orthographic", False) is True


def runone(args):
    engine, model, c, m, split = args
    g = getgate(split, c, m)
    ev = c["modes"][m]
    folder = ROOT / model / split / m
    dest = folder / (c["id"] + ".json")
    spec = (c, model, m, split, g)
    sig = digest(spec)
    if dest.exists():
        if read(dest)["input"] != sig:
            raise RuntimeError("frozen input changed")
        return
    obs = input_context(c, m)
    calls = {}
    results = []
    branches = {k: g[k]["authorized"] for k in HEADS}
    if c["task"] != "standard":
        branches["oracle"] = c["task"]
    for head, task in branches.items():
        row = initialize_row(c, m, model, head, task, split)
        results.append(row)
        if obs is None:
            row.update(status="missing", error=ev.get("reason", "missing_photo"))
            continue
        row["obs_id"] = obs["observation_id"]
        row["obs_first_error"] = obs.get("first_failure")
        row["obs_sha"] = obs["image_sha256"]
        row["feedback"] = "simulated_empty"
        if task == "standard":
            row.update(
                status="gate",
                error="not_authorized" if g[head].get("guard") else "standard",
            )
            continue
        if not obs["objects"]:
            row.update(status="missing_detection", error="empty_inventory")
            continue
        if task not in calls:
            calls[task] = fill(engine, model, task, c, obs, ev["arms"], folder / "raw")
        out = calls[task]
        row["evidence"] = str((folder / "raw" / (out["key"] + ".json")).relative_to(R))
        row["args"] = out.get("params")
        row["ms"] = out["ms"]
        row["tokens"] = out.get("response", {}).get("usage", {})
        if out.get("error"):
            row.update(error=out["error"], status="technical")
            continue
        started = time.perf_counter()
        try:
            preview = compile_one(
                task,
                row["args"],
                obs,
                ev["arms"],
                c["text"],
                mock_clear(obs, ev["arms"]),
                geometry=geometry(m, ev),
            )
            row.update(accepted=True, preview=preview, status="proposal")
        except (ValueError, KeyError) as e:
            row.update(status="fallback", error=str(e)[:150])
        row["compile_ms"] = 1000 * (time.perf_counter() - started)
        # Independent grading only here. No oracle labels on either model input or admission path.
        diff, decoded = grade(c, m, obs, row["args"], task)
        row.update(diff=diff, decoded=decoded, correct=row["accepted"] and not diff)
    save(dest, {"input": sig, "calls": len(calls), "rows": results})


def run(model, splits):
    engine = make_filler(model)
    for split in splits:
        cases = rows(split)
        tasks = [(engine, model, c, mode, split) for c in cases for mode in MODES]
        with ThreadPoolExecutor(1 if model == "stanza" else 5) as pool:
            for i, _ in enumerate(pool.map(runone, tasks)):
                if i % 50 == 0:
                    print(model, split, i, "/", len(tasks), flush=True)


def load(model, split):
    for c in rows(split):
        for mode in MODES:
            yield from read(ROOT / model / split / mode / (c["id"] + ".json"))["rows"]


def audit():
    from heads45 import key

    seen = {}
    for split, size in [("dev", 30), ("eval", 150), ("negative", 30)]:
        cases = rows(split)
        assert len(cases) == size and len({x["id"] for x in cases}) == size
        if split == "eval":
            assert sum(r["lang"] == "zh" for r in cases) == 120
        for c in cases:
            s = key(c["text"])
            if s in seen:
                raise ValueError(("duplicate", c["id"], seen[s]))
            seen[s] = c["id"]
            for m, e in c["modes"].items():
                if e.get("image") and m != "sim_truth":
                    observation(m, e)
        freeze(
            ROOT / f"frozen-{split}.json",
            {"n": len(cases), "fingerprint": digest(cases)},
        )
    return True


if __name__ == "__main__":
    if sys.argv[1] == "audit":
        print(audit())
    else:
        run(sys.argv[1], sys.argv[2:])
