"""Contrastive sentences for training the *domain* only. No new runtime verb classifier."""

from collections import Counter
import httpx
import numpy as np
from fit_router import fit
from fit46 import TRAIN, vectors
from paths46 import B, C, EMBED, MODEL, read, digest, save, freeze
from robot_agent_brain.models.route_readout import LABELS, request, features


def build():
    old = read(C / "training.json")["domain"]
    domain = old.copy()
    for i, spec in enumerate(TRAIN):
        a, b, x, y = spec.split()
        side = ("左", "后", "右", "前")[i % 4]
        arm = ("左手", "右臂", "右手", "机械臂", "左臂", "机械手", "机器人")[i % 7]
        pos = ("工作台中间", "桌面的右边", "台面左上角", "工作区后侧")[i % 4]
        pairs = {
            "scene_edit": [
                f"请往{pos}放一件新{a}",
                f"{pos}摆一件全新的{a}",
                f"想在{pos}放个新的{a}",
                f"给我在{b}旁边放上一件新的{a}",
                f"把{a}挪至{b}{side}边",
                f"把{a}移到{pos}",
                f"请将已有的{a}挪到{pos}",
                f"挪一下{a}，到{b}{side}侧",
                f"Shift my {x} over to the {y}'s left.",
                f"I'd like a brand new {x} near the {y}.",
            ],
            "robot_task": [
                f"帮忙用{arm}把{a}挪至{b}{side}边",
                f"用{arm}将{a}挪到{pos}",
                f"{arm}把{a}移到{b}{side}侧去",
                f"让{arm}挪一下{a}到{b}{side}边",
                f"麻烦{arm}拿起右边的{a}",
                f"将已有的{a}放在{pos}",
                f"把{a}放到{pos}去",
                f"放{a}到{b}{side}边",
                f"将{a}放进{b}中",
                f"Place my {x} on the workbench",
                f"Have your gripper shift a {x} closer to the {y}.",
            ],
            "scene_query": [f"{b}{side}侧有新{a}吗", f"刚才往{pos}加了什么", f"Did you add the new {x}?"],
            "scene_layout": [f"将现有{a}摆成一条折线", f"把全部{a}排成菱形", f"Line up the {x}s."],
        }
        for label, items in pairs.items():
            for t in items:
                if domain.setdefault(t, label) != label:
                    raise ValueError(t)
    extra = [t for t in domain if t not in old]
    freeze(C / "domain_extra.json", {t: domain[t] for t in extra})
    with httpx.Client(timeout=60, trust_env=False) as client:
        m = vectors(client, read(B / "heads/training.json"), list(old))
        for j in range(0, len(extra), 16):
            q = extra[j : j + 16]
            req = request(MODEL, q)
            path = C / "features" / (digest(req) + ".npy")
            if not path.exists():
                v = features(
                    client.post(EMBED + "/embeddings", json=req).raise_for_status().json(), MODEL, len(q)
                )
                np.save(path, v, allow_pickle=False)
            m.update(zip(q, np.load(path, allow_pickle=False), strict=True))
    out = C / "domain-paired.npz"
    meta = fit(domain, np.stack([m[t] for t in domain]), MODEL, out, labels=LABELS, ridge=1.0)
    save(
        out.with_suffix(".json"),
        dict(meta, sha256=digest(out.read_bytes()), counts=dict(Counter(domain.values()))),
    )
    print("fitted", len(domain))


if __name__ == "__main__":
    build()
