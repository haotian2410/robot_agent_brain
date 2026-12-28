"""Supplement only: attribute vs. replacement contrast. Never read replay or acceptance data here."""

from collections import Counter
import httpx
import numpy as np
from fit_router import fit
from fit46 import TRAIN, vectors
from paths46 import B, C, ROOT, EMBED, MODEL, LABELS_EDIT, read, freeze, digest
from robot_agent_brain.models.route_readout import request, features

ALT = ROOT / "calibration"


def examples():
    # Cross product of independent catalog-external nouns and attribute types.
    # The support boundary and thresholds are intentionally unchanged.
    for i, row in enumerate(TRAIN):
        a, b, x, y = row.split()
        hue, tint = [
            ("粉色", "pink"),
            ("灰色", "grey"),
            ("白色", "white"),
            ("棕色", "brown"),
            ("金色", "gold"),
        ][i % 5]
        hue2, h2 = [("橙色", "orange"), ("橄榄色", "olive"), ("紫色", "purple"), ("黑色", "black")][i % 4]
        shade = f"#{(i + 3) * 251219:06X}"
        quarter = ["中央", "左侧", "远端", "右边"][i % 4]
        for op, samples in {
            "update_properties": [
                f"把{a}改成{hue}",
                f"将{a}改成{hue2}吧",
                f"把{a}调成{shade}",
                f"把{a}的颜色换成{hue2}。",
                f"把{a}改成 {shade}",
                f"{a}换为{hue}",
                f"给{a}换成{hue}",
                f"把{a}涂为{hue2}",
                f"把{a}改成{hue2}吧",
                f"请给{a}改为{hue2}",
                f"帮我把这个{a}颜色调成{hue}吧",
                f"我想把{a}改为{shade}。",
                f"Make this {x} {tint}",
                f"Change this {x} to {h2} please",
                f"Set {x} to {shade}.",
            ],
            "add": [
                f"可以创建一个{a}吗",
                f"新增一只{b}",
                f"给台面{quarter}添一个{hue}的{a}",
                f"帮我增添一件{b}",
                f"往{b}后面新增一个{a}",
                f"在工作台上建立一个{b}。",
                f"On this work surface create a {x} at the {['center', 'left', 'back', 'right'][i % 4]}.",
            ],
            "remove": [
                f"把{a}删除",
                f"删除{b}",
                f"请帮我删掉{b}",
                f"给我去掉{a}。",
                f"Erase this {x} please.",
                f"Please delete my {y} from the table.",
            ],
            "standard": [
                f"能否把{a}换成{b}",
                f"把{a}改成{hue2}的{b}",
                f"请把{a}改成{hue}的{b}。",
                f"把{a}改成两个",
                f"把{a}改成{b}的颜色",
                f"把{a}调成原样",
                f"把该物件改成{shade}",
                f"把它改成{shade}",
                f"把{a}改成{hue}了吗",
                f"不用给{a}改成{hue}",
                f"把{a}改成{hue}再删除",
                f"把{a}改成{hue}，把{b}改成{hue2}",
                f"给我改成{shade}",
                f"把{a}全改成{hue}",
                f"Change the {x} into a {tint} {y}.",
                f"Is this {x} now {h2}?",
                f"Leave the {y} as it is.",
                f"Don't delete my {x}.",
            ],
        }.items():
            for s in samples:
                yield s, op


def train():
    old = read(C / "edited_training.json")
    labels = old.copy()
    for t, v in examples():
        if labels.setdefault(t, v) != v:
            raise ValueError("contradictory " + t)
    freeze(ALT / "edit-training.json", labels)
    with httpx.Client(trust_env=False, timeout=80) as c:
        m = vectors(c, read(B / "heads/training.json"), list(read(C / "training.json")["domain"]))
        # Preserve V4.6's frozen batches and fill only non-cached vectors.
        for sub in (old, labels):
            pending = [s for s in sub if s not in m]
            for j in range(0, len(pending), 16):
                block = pending[j : j + 16]
                data = request(MODEL, block)
                name = digest(data) + ".npy"
                target = ALT / "features" / name
                target.parent.mkdir(exist_ok=True, parents=True)
                source = C / "features" / name
                if not source.is_file():
                    source = target
                if not source.is_file():
                    values = features(
                        c.post(EMBED + "/embeddings", json=data).raise_for_status().json(),
                        MODEL,
                        len(block),
                    )
                    np.save(target, values, allow_pickle=False)
                m.update(zip(block, np.load(source, allow_pickle=False), strict=True))
                if not j % 160:
                    print("features", j, len(pending), flush=True)
    target = ALT / "edit-short.npz"
    if target.exists():
        raise RuntimeError("do not overwrite")
    out = fit(labels, np.stack([m[s] for s in labels]), MODEL, target, labels=LABELS_EDIT, ridge=0.17)
    freeze(
        ALT / "edit-short.json",
        dict(out, sha256=digest(target.read_bytes()), counts=dict(Counter(labels.values()))),
    )
    print(len(labels), len(old), flush=True)


if __name__ == "__main__":
    train()
