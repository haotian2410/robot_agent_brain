"""Optional CPU route head on a frozen, local Qwen model.

The model receives the source clauses, with no lexical hints or scene data.
A fitted four-way readout replaces autoregressive label generation. It has no
authority to issue a robot command. See scripts/fusion/fit_router.py.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..contracts.decomposition import SubtaskKind

TEMPLATE = ("<|im_start|>system\n将每条指令按主任务归为场景编辑、队形布局、机器人操作或查询。"
            "<|im_end|>\n<|im_start|>user\n{}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n意图：")
TEMPLATE_SHA = hashlib.sha256(TEMPLATE.encode()).hexdigest()
LABELS = tuple(sorted(kind.value for kind in SubtaskKind))
HEAD = "qwen-last-ridge2.v1"


def request(model: str, clauses: list[str]):
    if any("<|" in clause for clause in clauses):
        raise ValueError("invalid_role_marker")
    return {"model": model, "input": [TEMPLATE.format(clause) for clause in clauses],
            "encoding_format": "float"}


def features(response, model, count):
    import numpy as np

    entries = response["data"]
    if (response["model"] != model or response.get("truncated") or len(entries) != count or
            any(type(item["index"]) is not int or item.get("truncated") for item in entries)):
        raise ValueError("invalid_embedding_batch")
    entries = sorted(entries, key=lambda row: row["index"])
    if [item["index"] for item in entries] != list(range(count)):
        raise ValueError("invalid_embedding_indices")
    matrix = np.asarray([row["embedding"] for row in entries])
    if (matrix.dtype.kind not in "fiu" or matrix.ndim != 2 or not np.isfinite(matrix).all()
            or not np.allclose(np.linalg.norm(matrix, axis=1), 1, atol=.001)):
        raise ValueError("invalid_embedding_values")
    return matrix


def normalize(x):
    import numpy as np

    norm = np.linalg.norm(x, axis=1, keepdims=True)
    if not np.all(np.isfinite(norm) & (norm > 1e-7)):
        raise ValueError("invalid_feature_norm")
    return x / norm


DIRECT_LABELS = ("direct_robot", "standard")


class RouteReadout:
    """Closed numerical contract. No pickled classifiers or runtime fitting."""

    def __init__(self, path: Path, model: str, *, labels=LABELS, template_sha=TEMPLATE_SHA):
        self.labels = labels
        import numpy as np
        self.model = model
        with Path(path).open("rb") as raw:
            self.sha = hashlib.file_digest(raw, "sha256").hexdigest()
            raw.seek(0)
            with np.load(raw, allow_pickle=False) as bundle:
                meta = json.loads(bundle["manifest"].item())
                if (meta["head"] != HEAD or meta["template"] != template_sha or meta["model"] != model
                        or meta["labels"] != list(labels)):
                    raise ValueError("router_readout_incompatible")
                self.center, self.keys, self.weights = (bundle[k] for k in ("center", "keys", "weights"))
        n, width = self.keys.shape
        if (not n or not width or self.center.shape != (width,) or self.weights.shape != (n, len(labels))
                or any(not np.isfinite(a).all() for a in (self.center, self.keys, self.weights))):
            raise ValueError("router_readout_invalid")

    def scores(self, x):
        import numpy as np
        x = x.astype(self.center.dtype)
        if x.shape[1] != self.center.size:
            raise ValueError("router_readout_dimension_mismatch")
        projected = normalize(x - self.center)
        scores = (.5 + .5 * (projected @ self.keys.T))**2 @ self.weights
        if not np.isfinite(scores).all():
            raise ValueError("invalid_route_scores")
        return scores

    def decide(self, response, count, log, *, direct=None):
        import numpy as np
        from .fusion_router import RouteError

        x = features(response, self.model, count)
        scores = self.scores(x)
        if direct is not None:
            if direct.labels != DIRECT_LABELS or count != 1:
                raise ValueError("invalid_direct_readout")
            fast, standard = direct.scores(x)[0]
            log.update(direct_margin=float(fast - standard), direct_sha256=direct.sha)
        log["scores"] = [dict(zip(LABELS, row, strict=True)) for row in scores.tolist()]
        # A score margin is not a confidence probability. Reject numerical
        # ties everywhere, keep the wider abstention band for robot proposals.
        # Validated independently of the downstream action guard.
        top = scores.argmax(axis=1)
        margin = np.diff(np.sort(scores, axis=1)[:, -2:], axis=1).ravel()
        if np.any(margin <= 1e-5) or np.any((top == LABELS.index("robot_task")) & (margin < .04)):
            raise RouteError("router_ambiguous")
        return [SubtaskKind(LABELS[i]) for i in top]
