"""Train or assess the optional independent-task readout, never run a control job."""

import argparse
import json
from pathlib import Path

import httpx
import numpy as np
from fit_router import CORPUS, fit

from robot_agent_brain.models.fusion_router import DecisionRouter
from robot_agent_brain.models.route_readout import DIRECT_LABELS, features, request

MODEL = "Qwen3-0.6B"
URL = "http://127.0.0.1:8100/v1"


def families(file):
    label = None
    for line in (CORPUS / file).read_text(encoding="utf8").splitlines():
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            label = line[1:-1]
        else:
            yield label, line.split("|")


def training():
    # Match labels by the complete bilingual pair, never by file order.
    annotated = {tuple(pair): label for label, pair in families("direct_domain.txt")}
    rows = {}
    for label, pair in families("route_labels.txt"):
        binary = annotated.pop(tuple(pair)) if label == "robot_task" else "standard"
        for text in pair:
            rows[text] = binary
    if annotated:
        raise ValueError("stale direct annotations")
    for label, pair in families("direct_train.txt"):
        for text in pair:
            if rows.setdefault(text, label) != label:
                raise ValueError(text)
    return rows


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument(
        "--evaluate",
        type=Path,
        help="Existing four-way weights, evaluate instead of fitting",
    )
    cli.add_argument("--assessment", default="direct_eval.txt")
    args = cli.parse_args()
    samples = training()

    def normalized(text):
        return text.casefold().strip(" .。?!？！")

    training_keys = {normalized(text) for text in samples}
    with httpx.Client(timeout=60, trust_env=False) as client:
        if args.evaluate:
            router = DecisionRouter(URL, MODEL, client=client, weights=args.evaluate)
            router.enable_direct(args.output)
            for expected, pair in families(args.assessment):
                for text in pair:
                    if normalized(text) in training_keys:
                        raise ValueError("training overlap")
                    got = router.probe(text)
                    print(
                        json.dumps(
                            dict(expected=expected, direct=got, **router.calls[-1]),
                            ensure_ascii=False,
                        )
                    )
            return
        if args.output.exists():
            raise FileExistsError(args.output)
        texts = list(samples)
        vectors = []
        for i in range(0, len(texts), 16):
            batch = texts[i : i + 16]
            response = client.post(URL + "/embeddings", json=request(MODEL, batch))
            response.raise_for_status()
            vectors.append(features(response.json(), MODEL, len(batch)))
        print(
            json.dumps(
                fit(
                    samples,
                    np.vstack(vectors),
                    MODEL,
                    args.output,
                    labels=DIRECT_LABELS,
                    ridge=0.07,
                )
            )
        )


if __name__ == "__main__":
    main()
