"""Shared, isolated storage and immutable experiment keys. Never import control adapters."""

import hashlib
import json
import os
import time
from pathlib import Path

R = Path(os.environ["R"]).resolve()
if "fusion-v45" not in R.parts:
    raise RuntimeError("choose a fusion-v45 run")
MODES = ("sim_truth", "sim_vision", "real")
HEADS = ("original", "single")
MODELS = ("stanza", "06", "4b")


def digest(obj):
    raw = (
        obj
        if isinstance(obj, bytes)
        else json.dumps(
            obj, sort_keys=True, ensure_ascii=False, allow_nan=False
        ).encode()
    )
    return hashlib.sha256(raw).hexdigest()


def read(p):
    return json.loads(Path(p).read_text())


def save(p, data):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    temp = p.with_suffix(f".{os.getpid()}.{time.monotonic_ns()}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))
    temp.replace(p)


def rows(name):
    return [
        json.loads(x)
        for x in (R / "single_task" / f"{name}.jsonl").read_text().splitlines()
        if x
    ]


def freeze(p, d):
    if p.exists() and read(p) != d:
        raise ValueError("frozen inputs differ: " + str(p))
    if not p.exists():
        save(p, d)


def quant(xs):
    import numpy as np

    return (
        {
            "n": len(xs),
            "mean": round(float(np.mean(xs)), 2),
            "p50": round(float(np.median(xs)), 2),
            "p95": round(float(np.percentile(xs, 95)), 2),
        }
        if xs
        else {"n": 0}
    )
