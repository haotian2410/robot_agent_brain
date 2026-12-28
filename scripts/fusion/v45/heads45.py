"""Paired task readouts. Reuse one last-token embedding across both heads, never across templates."""

import re
import sys
import time
from collections import Counter

import httpx
import numpy as np
from fit_router import fit
from fit_tasks import corpus
from shared45 import HEADS, R, digest, freeze, rows, save

from robot_agent_brain.models.route_readout import RouteReadout, features
from robot_agent_brain.v4.task_head import (
    TASK_LABELS,
    classify,
    embedding_request,
    template_sha,
)

MODEL = "Qwen3-0.6B"
ROOT = R / "classification"
URL = "http://127.0.0.1:8150/v1/embeddings"


def training():
    # Separate, factory/office-domain paired templates. No labels derived from the test suite.
    nouns = [
        "橡皮圈",
        "海绵块",
        "绘图尺",
        "小砝码",
        "印泥盒",
        "长尾夹",
        "纸卷",
        "紫色卡片",
        "右边的木珠",
        "左侧的橙色纽扣",
        "绿色线团",
        "小扳手",
    ]
    en = [
        "rubber band",
        "sponge block",
        "ruler",
        "small weight",
        "ink pad",
        "binder clip",
        "paper roll",
        "purple card",
        "wooden bead on the right",
        "orange button on the left",
        "green spool",
        "small wrench",
    ]
    rests = [
        "零件碟",
        "水壶",
        "标签架",
        "收件格",
        "收纳桶",
        "灰色文件袋",
        "键盘",
        "黄色纸箱",
        "工具架",
        "资料夹",
        "餐垫",
        "瓷盘",
    ]
    ref = [
        "parts dish",
        "pitcher",
        "label rack",
        "inbox",
        "storage bin",
        "gray envelope",
        "keyboard",
        "yellow carton",
        "tool rack",
        "folder",
        "mat",
        "china dish",
    ]
    loc = [
        "内",
        "上方",
        "下层的空位",
        "最右边的格子",
        "里",
        "里面",
        "前面",
        "后方",
        "右侧",
        "左侧",
        "一角",
        "旁边",
    ]
    rel = [
        "in",
        "on",
        "on the lower shelf of",
        "in the far right slot of",
        "inside",
        "into",
        "in front of",
        "behind",
        "to the right of",
        "left of",
        "at a corner of",
        "next to",
    ]
    mechanisms = [
        "第一层文件屉",
        "下方的柜门",
        "右侧的储物门",
        "烤箱",
        "储藏柜",
        "第二层工具屉",
        "上方的移门",
        "洗衣机门",
    ]
    units = [
        "top filing drawer",
        "lower cabinet door",
        "locker on the right",
        "oven",
        "storage cabinet",
        "second tool drawer",
        "upper sliding door",
        "washer door",
    ]
    families = []

    def pair(kind, z, e, key):
        families.append({"task": kind, "zh": z, "en": e, "family": key})

    for i, (n, a) in enumerate(zip(nouns, en)):
        for k, (z, e) in enumerate(
            [
                ("麻烦抓一下", "Grab the "),
                ("用左臂拿起", "Use the left gripper to pick up the "),
                ("请夹起来", "Lift the "),
                ("右手去取", "Take hold of the "),
            ]
        ):
            pair("PickUp", z + n, e + a, f"lift{k}")
        for k in range(7):
            j = (i + 5 * k) % len(rests)
            r, b = rests[j], ref[j]
            z = (
                (
                    "帮忙把",
                    "请你将",
                    "右臂把",
                    "用左手把",
                    "给我把",
                    "机械手把",
                    "麻烦将",
                )[k]
                + n
                + ("搁到", "放在", "放到", "摆在", "安放到", "放至", "摆到")[k]
                + r
                + loc[j]
            )
            e = (
                (
                    "Set the ",
                    "Could you put the ",
                    "With the right arm place the ",
                    "Using your left hand put the ",
                    "Transfer the ",
                    "Place the ",
                    "Please position the ",
                )[k]
                + a
                + " "
                + rel[j]
                + " the "
                + b
            )
            pair("PickAndPlace", z, e, f"transfer{k}")
        pair(
            "standard",
            f"{n}和{rests[i]}一起装箱",
            f"Pack the {a} and the {ref[i]} together",
            "set",
        )
        pair("standard", f"先拿{n}再关门", f"Lift the {a} then shut the door", "chain")
        pair("standard", f"不要碰{n}", f"Leave the {a} alone", "prohibition")
        pair(
            "standard",
            f"剩下的也放到{rests[i]}里",
            f"Put the rest into the {ref[i]} too",
            "ellipsis",
        )
        pair(
            "standard",
            f"把{n}放进关着的储藏柜",
            f"Place the {a} in a closed locker",
            "blocked",
        )
    for i, u in enumerate(mechanisms):
        for task, prefixes in [
            (
                "Open",
                [
                    ("帮忙打开", "Get the {} open"),
                    ("右手拉开", "Open the {} using the right hand"),
                    ("请开启", "Please open the {}"),
                    ("用左臂打开", "Open the {} with the left arm"),
                ],
            ),
            (
                "Close",
                [
                    ("请关好", "Close the {} please"),
                    ("把", "Shut the {}"),
                    ("左臂关上", "Close the {} using your left arm"),
                    ("右手合上", "Use your right arm to shut the {}"),
                ],
            ),
        ]:
            for k, (z, e) in enumerate(prefixes):
                pair(
                    task,
                    z + u + ("推回去" if z == "把" else ""),
                    e.format(units[i]),
                    task + str(k),
                )
    # Use existing negatives for domain coverage. Do not copy historical positive examples.
    return families


def vector(client, visual, texts):
    data = embedding_request(MODEL, texts, visual)
    res = client.post(URL, json=data).raise_for_status().json()
    return features(res, MODEL, len(texts))


def embed(texts, v):
    with httpx.Client(timeout=95, trust_env=False) as c:
        for j in range(0, len(texts), 16):
            q = texts[j : j + 16]
            path = ROOT / "features" / f"{digest(embedding_request(MODEL, q, v))}.npy"
            path.parent.mkdir(exist_ok=True, parents=True)
            if not path.exists():
                mat = vector(c, v, q)
                np.save(path, mat, allow_pickle=False)
            yield np.load(path, allow_pickle=False)


def key(s):
    return re.sub(r"[\W_]+", "", s.casefold())


def fit_both():
    f = training()
    samples = {q: r["task"] for r in f for q in (r["zh"], r["en"])}
    # Balance historical abstentions with direct commands. Fixed subsets before formal inference.
    import random

    from shared45 import read

    rng = random.Random(4501)
    old = (
        read(ROOT / "round1/train.json")["samples"]
        if (ROOT / "round1/train.json").exists()
        else {}
    )
    extra = list(corpus().items())
    rng.shuffle(extra)
    negative = 0
    for t, c in extra:
        if c == "standard":
            if negative >= 70:
                continue
            negative += 1
        samples.setdefault(t, c)
    freeze(ROOT / "train.json", {"families": f, "samples": samples})
    print(Counter(samples.values()), flush=True)
    for visual, name in enumerate(("truth", "vision")):
        out = ROOT / f"{name}.npz"
        if out.exists():
            continue
        # Reuse byte-identical previous embedding batches, before selecting the training subset.
        previous = (
            dict(zip(old, np.vstack(list(embed(list(old), bool(visual))))))
            if old
            else {}
        )
        missing = [x for x in samples if x not in previous]
        if missing:
            previous.update(zip(missing, np.vstack(list(embed(missing, bool(visual))))))
        matrix = np.stack([previous[x] for x in samples])
        manifest = fit(
            samples,
            matrix,
            MODEL,
            out,
            labels=TASK_LABELS,
            ridge=0.07,
            template_sha=template_sha(visual),
        )
        save(ROOT / f"{name}.json", manifest)
        print(name, manifest, flush=True)


def protect(task, text, visual):
    if task == "standard" or visual:
        return task, None
    from robot_agent_brain.contracts.decomposition import SubtaskKind
    from robot_agent_brain.models.fusion_router import protect_actions
    from robot_agent_brain.semantics.action_language import robot_arrangement
    from robot_agent_brain.semantics.task_domain_policy import explicit_dual_arm

    try:
        protect_actions([text], [SubtaskKind.ROBOT_TASK])
        if explicit_dual_arm(text) or robot_arrangement(text):
            return "standard", "complex"
        return task, None
    except ValueError as ex:
        return "standard", str(ex)[:120]
    except Exception as ex:
        if type(ex).__name__ != "RouteError":
            raise
        return "standard", str(ex)[:120]


class Heads:
    def __init__(self):
        self.domain = RouteReadout(R / "baselines/06.npz", MODEL)
        self.weights = {
            (bool(v), k): RouteReadout(
                root / (n + ".npz"),
                MODEL,
                labels=TASK_LABELS,
                template_sha=template_sha(v),
            )
            for v, n in enumerate(("truth", "vision"))
            for k, root in zip(HEADS, [R / "baselines", ROOT])
        }
        self.client = httpx.Client(trust_env=False, timeout=20)

    def probe(self, text, visual):
        t = time.perf_counter()
        matrix = vector(self.client, visual, [text])
        emb = time.perf_counter() - t
        d = {}
        for k in HEADS:
            before = time.perf_counter()
            gate = classify(
                matrix,
                self.weights[visual, k],
                0.2 if k == "original" else 0.12,
                None if visual else self.domain,
                0.30,
            )[0]
            gate["authorized"], gate["guard"] = protect(gate["task"], text, visual)
            gate.update(
                embedding_ms=1000 * emb, head_ms=(time.perf_counter() - before) * 1000
            )
            d[k] = gate
        return d


def run(split):
    from shared45 import read

    cases = rows(split)
    train = read(ROOT / "train.json")["samples"]
    norm = {key(t) for t in train}
    overlap = [r["text"] for r in cases if key(r["text"]) in norm]
    save(ROOT / f"overlap-{split}.json", overlap)
    head = Heads()
    for vision in (False, True):
        name = "vision" if vision else "truth"
        for case in cases:
            f = ROOT / split / name / (str(case["id"]) + ".json")
            if f.exists() and read(f)["text"] == case["text"]:
                continue
            d = head.probe(case["text"], vision)
            save(f, {"text": case["text"], "expected": case["task"], "heads": d})
        print(split, name, len(cases))


if __name__ == "__main__":
    for s in sys.argv[1:]:
        fit_both() if s == "fit" else run(s)
