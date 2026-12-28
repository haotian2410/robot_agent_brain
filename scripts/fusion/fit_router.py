"""Fit only the four-way readout against frozen development instructions."""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

import httpx
import numpy as np

from robot_agent_brain.models.route_readout import HEAD, LABELS, TEMPLATE_SHA, features, normalize, request

# No expansion by glob. Do not accidentally include future assessments.
DEV_FILES = ("blind", "evaluation", "unseen", "acceptance", "extra", "field", "final", "release")
CORPUS = Path(__file__).resolve().parents[2] / "examples" / "fusion_v2"


def corpus():
    rows = {}
    for name in DEV_FILES:
        key = None
        for line in (CORPUS / f"route_{name}.txt").read_text().splitlines():
            if line.startswith("[") and line.endswith("]"):
                key = line[1:-1]
                continue
            for text in line.split("|"):
                if not text:
                    continue
                if key not in LABELS or text in rows:
                    raise ValueError("duplicate or unlabelled training row")
                rows[text] = key
    return rows


def fit(samples, matrix, model, output, *, labels=LABELS, ridge=1.0, template_sha=TEMPLATE_SHA):
    if matrix.ndim != 2 or len(matrix) != len(samples) or set(samples.values()) != set(labels):
        raise ValueError("unbalanced readout contract")
    mean = matrix.mean(axis=0)
    keys = normalize(matrix - mean)
    kernel = (.5 + .5 * (keys @ keys.T))**2
    # Kernel ridge regression on centered one-hot targets, lambda=1 for the original four-way head.
    y = np.eye(len(labels))[[labels.index(x) for x in samples.values()]] - 1/len(labels)
    weights = np.linalg.solve(kernel + ridge * np.eye(len(kernel)), y)
    manifest = dict(model=model, head=HEAD, labels=labels, template=template_sha,
                    ridge=ridge, examples=len(samples), features=matrix.shape[1],
                    corpus_sha256=hashlib.sha256(json.dumps(samples, sort_keys=True).encode()).hexdigest())
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as handle:
        path = Path(handle.name)
        try:
            np.savez_compressed(handle, manifest=json.dumps(manifest), center=mean.astype('float32'),
                                keys=keys.astype('float32'), weights=weights.astype('float32'))
            handle.flush()
            path.replace(output)
        finally:
            path.unlink(missing_ok=True)
    return manifest


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("size", choices=["0.6", "1.7"])
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    if args.output.exists():
        cli.error("Select a new output path to keep earlier measurements reproducible.")
    model = f"Qwen3-{args.size}B"
    port = 8100 if args.size == "0.6" else 8101
    samples = corpus()
    texts = list(samples)
    vectors = []
    with httpx.Client(timeout=120, trust_env=False) as http:
        for i in range(0,len(texts),16):
            chunk = texts[i:i+16]
            response = http.post(f"http://127.0.0.1:{port}/v1/embeddings", json=request(model,chunk))
            response.raise_for_status()
            vectors.append(features(response.json(),model,len(chunk)))
            if i % 400 == 0:
                print(i+len(chunk),"/",len(texts),flush=True)
    print(json.dumps(fit(samples, np.vstack(vectors), model, args.output),indent=2))


if __name__ == "__main__":
    main()
