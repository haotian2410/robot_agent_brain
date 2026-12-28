"""Single JEV decision, same abstention margins. No word-based second domain vote."""

from functools import lru_cache

import httpx
from heads45 import MODEL, TASK_LABELS, RouteReadout, classify, template_sha
from transfer.train import Branch

from grounding.policy import DOMAIN_MIN, TASK_MIN, TRANSFER, combined, constraint_veto
from grounding.workspace import ROOT


@lru_cache(maxsize=2)
def heads(visual):
    directory = ROOT / "classification/balanced"
    # Do not even open a simulation domain weight in a camera session.
    head = RouteReadout(
        directory / ("vision.npz" if visual else "truth.npz"),
        MODEL,
        labels=TASK_LABELS,
        template_sha=template_sha(visual),
    )
    domain = None if visual else RouteReadout(directory / "domain.npz", MODEL)
    return head, domain


def decide(raw, text, visual):
    pooled = raw["task"] == "standard" and combined(raw, visual)
    task = TRANSFER if pooled else raw["task"]
    guard = constraint_veto(text) if task != "standard" else None
    candidate = "standard" if guard else task
    return dict(
        raw,
        pooled=pooled,
        authorized=candidate,
        binding_required=candidate == TRANSFER,
        guard=guard,
    )


class SingleBranch(Branch):
    def __init__(self):
        self.client = httpx.Client(trust_env=False, timeout=20)

    def decode(self, x, text, visual, original=None):
        if original is not None:
            raise ValueError("unsupported_readout")
        weights, domain = heads(visual)
        return decide(
            classify(x, weights, TASK_MIN, domain, DOMAIN_MIN)[0], text, visual
        )
