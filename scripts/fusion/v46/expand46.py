"""Edit-head calibration using new training families, never holdout predictions."""

from collections import Counter
import httpx
import numpy as np
from fit46 import TRAIN, vectors
from fit_router import fit
from paths46 import MODEL, EMBED, B, C, LABELS_EDIT, read, save, digest, freeze
from robot_agent_brain.models.route_readout import request, features


def extended():
    base = read(B / "heads/training.json")
    old = read(C / "training.json")
    labels = old["edit"].copy()
    for i, row in enumerate(TRAIN):
        a, b, x, y = row.split()
        # Minimal pairs neutralize the spurious correlation of bare 加 with plural counts.
        samples = {
            "add": [
                f"加一个{a}",
                f"给我加个{a}",
                f"加一件蓝的{a}到桌面上",
                f"放个新{a}在桌上",
                f"往{b}前面加个{a}",
                f"能给桌上增加一个{a}吗",
                f"加一把{a}在台面",
                f"加一个{a}就好",
                f"桌上放一件全新的{a}",
                f"请新建一件{a}",
                f"帮我创建一个紫色的{a}",
                f"在桌面添上一个{a}",
                f"Add a {x}.",
                f"Can you create a {x} for me?",
                f"Could you add one {x} here?",
                f"I want a new {x} next to a {y}",
                f"Please put a new {x} on my desk",
                f"Would you insert a {x} on the desk?",
            ],
            "remove": [
                f"请把{a}从桌上删除",
                f"把那一个{a}删去",
                f"帮忙移除{a}吧",
                f"Can you delete a {x} for me?",
                f"Please remove a single {x}.",
            ],
            "update_properties": [
                f"把{a}涂上黑色",
                f"把{a}的颜色改为#224477",
                f"将{a}刷成白色吧",
                f"Please change the color of the {x} to gold",
                f"Could you recolor the {x} pink?",
            ],
            "standard": [
                f"增加两件红色{a}",
                f"请添加几个{a}",
                f"别给我加{a}",
                f"给我加{a}和{b}",
                f"Have you added the {x}?",
                f"Don't add a {x}.",
                f"Could you put the {x} on the {y}?",
                f"Put the {x} beside the {y}.",
            ],
        }
        for label, items in samples.items():
            for t in items:
                if labels.setdefault(t, label) != label:
                    raise ValueError(t)
    freeze(C / "edited_training.json", labels)
    with httpx.Client(timeout=60, trust_env=False) as c:
        # Preserve the old/domain batch boundaries so vectors are reusable.
        m = vectors(c, base, list(old["domain"]))
        missing = [k for k in labels if k not in m]
        for j in range(0, len(missing), 16):
            q = missing[j : j + 16]
            req = request(MODEL, q)
            path = C / "features" / (digest(req) + ".npy")
            if not path.exists():
                v = features(
                    c.post(EMBED + "/embeddings", json=req).raise_for_status().json(), MODEL, len(q)
                )
                np.save(path, v, allow_pickle=False)
            m.update(zip(q, np.load(path, allow_pickle=False), strict=True))
    p = C / "edit.npz"
    meta = fit(labels, np.stack([m[k] for k in labels]), MODEL, p, labels=LABELS_EDIT, ridge=0.17)
    save(
        p.with_suffix(".json"),
        dict(meta, sha256=digest(p.read_bytes()), counts=dict(Counter(labels.values()))),
    )


if __name__ == "__main__":
    extended()
