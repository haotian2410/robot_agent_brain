"""Isolated vector cache with a separate template namespace per modality."""

import httpx
import numpy as np
from fit_router import corpus
from heads45 import MODEL, embedding_request, vector
from shared45 import R, digest, read

from transfer.paths import OUT

ROOT = OUT / "round2/jev"
CACHE = ROOT / "features"


def batch(c, texts, visual):
    for j in range(0, len(texts), 16):
        q = texts[j : j + 16]
        sha = digest(embedding_request(MODEL, q, visual))
        name = sha + ".npy"
        path = R / "classification/features" / name
        if not path.exists():
            path = CACHE / name
        if not path.exists():
            CACHE.mkdir(exist_ok=True, parents=True)
            mat = vector(c, visual, q)
            tmp = path.with_suffix(".tmp")
            with tmp.open("wb") as f:
                np.save(f, mat, allow_pickle=False)
            tmp.replace(path)
        m = np.load(path, allow_pickle=False)
        if len(m) != len(q) or not np.isfinite(m).all():
            raise RuntimeError("invalid_features")
        yield from zip(q, m)
        if j and j % 320 == 0:
            print("embedded", j, "/", len(texts), flush=True)


def originals(c, v):
    old = list(read(R / "classification/round1/train.json")["samples"])
    active = list(read(R / "classification/train.json")["samples"])
    res = dict(batch(c, old, v))
    res.update(batch(c, [x for x in active if x not in res], v))
    if not v:
        res.update(batch(c, list(corpus()), False))
    return res


if __name__ == "__main__":
    with httpx.Client(timeout=150, trust_env=False) as client:
        for visual in (False, True):
            res = originals(client, visual)
            print("originals", visual, len(res), flush=True)
