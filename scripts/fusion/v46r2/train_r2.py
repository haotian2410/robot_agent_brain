"""Extend the edit head only. No test records, OLS names or session content in training."""

from collections import Counter
import hashlib
import json
from pathlib import Path

import httpx
import numpy as np

from fit46 import vectors, TRAIN
from fit_router import fit
from paths46 import B, C, MODEL, EMBED, LABELS_EDIT, ROOT, digest, read, freeze
from robot_agent_brain.models.route_readout import features, request

DEST = ROOT / "round2/training"


def pairs():
    # Separate lexical families from the assets used to exercise the planner.
    for i, spec in enumerate(TRAIN):
        a, b, x, y = spec.split()
        c, u = [
            ("白色", "white"),
            ("橙色", "orange"),
            ("紫色", "purple"),
            ("青色", "cyan"),
            ("黄色", "yellow"),
            ("棕色", "brown"),
            ("绿色", "green"),
            ("灰色", "gray"),
        ][i % 8]
        side, h = [("左", "left"), ("右", "right"), ("前", "front"), ("后", "back")][
            i % 4
        ]
        other = ("后", "前", "右", "左")[i % 4]
        box, en = (
            "周转箱 bin",
            "料斗 hopper",
            "收纳袋 pouch",
            "储物格 cubby",
            "纸盒 carton",
        )[i % 5].split()
        f = ("先", "先", "再", "再")[i % 4]
        each = ("件", "个", "只", "根", "枚", "把")[i % 6]
        mark = ("", "。", "！")[i % 3]
        for op, phrases in {
            "add": [
                f"{f}增加一{each}{a}{mark}",
                f"给我先添个{b}",
                f"在桌上再添加一个{c}的{a}",
                f"再来加一件{a}吧",
                f"先在桌面{side}边创建一个{b}",
                f"在工作台{side}{other}角再新增一个{b}",
                f"桌面{side}侧新建一{each}{a}。",
                f"再往{b}{side}边加一件{a}",
                f"在{c}{b}的{side}方先创建一个{a}。",
                f"添加一个{a}到{b}的{side}侧",
                f"先给{b}旁边添个{a}",
                f"给桌面加个空{box}{mark}",
                f"先新增一只空的{box}到桌上",
                f"First add a {x}.",
                f"Please add one more {y} on the {h} of the table.",
                f"On the desk create an empty {en} near the {x}.",
                f"Add a {u} {x} to the {h} of the {y}.",
            ],
            "update_properties": [
                f"把{a}改成{c}",
                f"把{b}改成{c}。",
                f"把最{side}边的{a}改成{c}{mark}",
                f"将最{side}面的{b}涂成{c}",
                f"把{side}侧的{a}改成{c}吧",
                f"把{b}颜色改成{c}",
                f"给{a}改成{c}。",
                f"帮我把{a}改成{c}",
                f"{b}改成{c}",
                f"把{b}改成#{(i + 9) * 246071:06X}",
                f"将{a}调为{c}",
                f"Change the {x} to {u}.",
                f"Paint the {h} {y} {u}.",
                f"Change the color of the {x} to {u}.",
            ],
            "remove": [
                f"把{side}边的{a}删掉",
                f"请把{b}移除。",
                f"Delete the {y} on the {h}.",
            ],
            "standard": [
                f"先加一件{a}，再删掉{b}",
                f"先给{a}改成{c}，再添加一个{b}。",
                f"{f}增加两件{a}",
                f"在{b}{side}边再加三个{a}",
                f"再往桌面上加一件{a}和一件{b}",
                f"不要再加{a}",
                f"你有没有先增加一个{a}？",
                f"先加一个{a}再往{side}移动十厘米",
                f"先把{a}挪到{b}{side}方",
                f"把{a}再移到桌面{side}侧",
                f"用机械臂挪动{a}",
                f"在{b}的{side}边放一个{a}",
                f"先把{a}放到{b}旁边",
                f"把{b}改成{c}的{a}",
                f"把{a}改成{b}。",
                f"没有要把{a}改成{c}",
                f"把那一批{a}改成{c}",
                f"把{a}改成{c}了吗？",
                f"把{a}改成之前的颜色",
                f"把{a}和{b}改成{c}",
                f"先清空{box}再加{a}",
                f"把{a}放到空{box}里",
                f"再删除一个{a}",
                f"First move the {x} onto the {y}.",
                f"Add two {x}s and a {y}.",
                f"Change the {x} into a {u} {y}.",
                f"Do not add a {y}.",
                f"Put the {x} inside an empty {en}.",
            ],
        }.items():
            for value in phrases:
                yield value, op
    for text in (
        "再加上刚刚那个",
        "先增加一个",
        "也来一个",
        "再加个一样的",
        "改成刚才的颜色",
        "再增加一样的那个东西",
        "给我再添一个吧",
        "把最前边那个删了",
        "再加上它",
        "Add one more like that",
        "Please make another one.",
        "Add this again.",
    ):
        yield text, "standard"


def extend(client, pool, labels):
    missing = [k for k in labels if k not in pool]
    for j in range(0, len(missing), 16):
        block = missing[j : j + 16]
        payload = request(MODEL, block)
        cache = C / "features" / (digest(payload) + ".npy")
        if not cache.exists():
            values = features(
                client.post(EMBED + "/embeddings", json=payload)
                .raise_for_status()
                .json(),
                MODEL,
                len(block),
            )
            tmp = cache.with_suffix(".tmp")
            with tmp.open("wb") as out:
                np.save(out, values, allow_pickle=False)
            tmp.replace(cache)
        mat = np.load(cache, allow_pickle=False)
        if mat.shape != (len(block), 1024) or not np.isfinite(mat).all():
            raise ValueError(cache)
        pool.update(zip(block, mat, strict=True))
        if j % 160 == 0:
            print("embedding", j, len(missing), flush=True)


def train():
    old = read(C / "edited_training.json")
    parent = read(C / "edit.json")
    assert (
        hashlib.sha256(json.dumps(old, sort_keys=True).encode()).hexdigest()
        == parent["corpus_sha256"]
    )
    labels = old.copy()
    for phrase, label in pairs():
        if label != labels.setdefault(phrase, label):
            raise ValueError((phrase, label, labels[phrase]))
    DEST.mkdir(exist_ok=True, parents=True)
    freeze(DEST / "labels.json", labels)
    with httpx.Client(trust_env=False, timeout=60) as cl:
        pool = vectors(
            cl,
            read(B / "heads/training.json"),
            list(read(C / "training.json")["domain"]),
        )
        extend(cl, pool, old)
        extend(cl, pool, labels)
    path = DEST / "edit.npz"
    if path.exists():
        raise FileExistsError(path)
    # Retain both the ridge and runtime margin cutoffs of the frozen V4.6.
    summary = fit(
        labels,
        np.stack([pool[x] for x in labels]),
        MODEL,
        path,
        labels=LABELS_EDIT,
        ridge=parent["ridge"],
    )
    summary.update(
        parent=parent["sha256"],
        counts=dict(Counter(labels.values())),
        sha256=digest(path.read_bytes()),
        new=len(labels) - len(old),
    )
    freeze(DEST / "edit.json", summary)
    print(summary, flush=True)


if __name__ == "__main__":
    train()
