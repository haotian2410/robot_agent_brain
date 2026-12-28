"""Fit the sim and vision task readouts on the same bilingual training families."""

import argparse
import json
from pathlib import Path

import httpx
import numpy as np
from direct_router import MODEL, URL, families, training
from fit_router import fit

from robot_agent_brain.models.route_readout import features
from robot_agent_brain.v4.task_head import TASK_LABELS, embedding_request, template_sha


def corpus():
    annotations = {t: label for label, pair in families("task_train.txt") for t in pair}
    for t, label in training().items():
        if label == "standard":
            if annotations.setdefault(t, label) != label:
                raise ValueError(t)
        elif t not in annotations:
            raise ValueError(t)
    return annotations


def embed(client, texts, visual):
    for i in range(0, len(texts), 16):
        batch = texts[i : i + 16]
        res = client.post(
            URL + "/embeddings", json=embedding_request(MODEL, batch, visual)
        )
        yield features(res.raise_for_status().json(), MODEL, len(batch))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    samples = corpus()
    with httpx.Client(timeout=90, trust_env=False) as client:
        for visual, name in enumerate(("truth", "vision")):
            path = args.directory / (name + ".npz")
            if path.exists():
                raise FileExistsError(path)
            matrix = np.vstack(list(embed(client, list(samples), visual)))
            print(
                json.dumps(
                    fit(
                        samples,
                        matrix,
                        MODEL,
                        path,
                        labels=TASK_LABELS,
                        ridge=0.07,
                        template_sha=template_sha(visual),
                    )
                ),
                flush=True,
            )
