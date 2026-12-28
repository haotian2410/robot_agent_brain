"""Round 2 trainable readouts. No new authorization rules or threshold relaxation."""

from __future__ import annotations

import sys
import time
from collections import Counter

import httpx
import numpy as np
from fit_router import corpus, fit
from heads45 import (
    MODEL,
    TASK_LABELS,
    Heads,
    RouteReadout,
    classify,
    key,
    protect,
    template_sha,
    vector,
)
from shared45 import R, digest, freeze, read, rows, save

from transfer.features import ROOT, batch, originals
from transfer.paths import OUT


def augment():
    # Paired industrial & stationery commands. Build the string sets before running any classifier.
    pairs = [
        ("绝缘垫", "定位块", "gasket", "locator"),
        ("紫色垫片", "测量仪", "purple shim", "gauge"),
        ("蓝色键帽", "遥控器", "blue keycap", "remote"),
        ("右边的磁环", "底座", "rightmost magnet", "base"),
        ("灰色夹子", "画板", "gray clip", "drawing board"),
        ("打孔器", "便签本", "hole punch", "notepad"),
        ("短铅芯", "卷尺", "short lead", "tape measure"),
        ("皮塞", "焊台", "stopper", "soldering station"),
        ("白色刷头", "磁铁", "white brush head", "magnet"),
        ("左侧的印章", "字典", "stamp on the left", "dictionary"),
        ("小弹簧", "垫板", "small spring", "mount"),
        ("铜片", "支座", "copper sheet", "stand"),
    ]
    boxes = [
        ("周转箱", "transfer bin"),
        ("备件箱", "spares container"),
        ("纸袋", "paper bag"),
        ("纸盒", "carton"),
    ]
    directions = [
        ("左边", "to the left of"),
        ("右侧", "to the right of"),
        ("前边", "in front of"),
        ("后头", "behind"),
        ("旁边", "next to"),
        ("附近", "near"),
    ]
    records = []

    def pair(tag, domain, z, e):
        records.extend((t, tag, domain) for t in (z, e))

    for i, (s, d, x, y) in enumerate(pairs):
        b, bx = boxes[i % len(boxes)]
        arm, hand = (
            ("用右臂", "right"),
            ("用左手", "left"),
            ("用右手", "right"),
            ("用左臂", "left"),
        )[i % 4]
        verb, eng = (("放", "place"), ("摆", "set"), ("搁", "put"), ("置", "leave"))[
            i % 4
        ]

        def p(z, e):
            pair("PickAndPlace", "robot_task", z, e)

        for j in range(6):
            a, h = directions[(j + i) % 6]
            z = f"{d}{a}"
            w = f"the {x} {h} the {y}"
            phr = [
                (f"{s}{verb}到{z}", f"{eng} {w}"),
                (f"{arm}将{s}摆在{z}", f"With your {hand} hand, set {w}."),
                (f"{s}放{z}就好", f"Put {w}, please"),
                (f"把{s}轻轻放到{z}", f"Please put {w}."),
                (f"{d}{a}请放一个{s}", f"{h.capitalize()} the {y}, place the {x}."),
                (f"请把{s}{verb}在{z}", f"{eng.capitalize()} {w} using the {hand} arm"),
            ][j]
            p(*phr)
        p(f"{s}收进{b}里面", f"Put the {x} inside the {bx}.")
        p(f"{arm}把{s}放到{d}上方", f"Use your {hand} hand to place the {x} on the {y}")
        p(f"拿起{s}放入{b}", f"Pick up the {x} and put it into the {bx}")
        p(f"把{s}叠放在{d}上", f"Stack the {x} on top of the {y}")
        p(f"{arm}将{s}摆到{d}上面", f"Set the {x} on the {y} with the {hand} arm")
        p(f"请将{s}收到{b}里", f"Drop the {x} into the {bx}")
        p(
            f"把左边的{d}放在右边的{d}前面",
            f"Place the left {y} in front of the right {y}.",
        )
        p(
            f"请将右边的{d}叠在另一件上面",
            f"Stack the {y} on the right on the other one.",
        )
        p(
            f"把{d}后面的{s}抓起放到{b}里",
            f"Pick the {x} behind the {y} and put it inside the {bx}",
        )
        pair(
            "PickUp",
            "robot_task",
            f"{arm}拿起{s}保持住",
            f"Lift the {x} with your {hand} arm",
        )
        pair("PickUp", "robot_task", f"把{s}拿起来吧", f"Pick up the {x}, please")
        for z, e, k in [
            (f"新建一个{s}放在{d}旁边", f"Create a {x} near the {y}", "scene_edit"),
            (
                f"把{s}向右移动两厘米",
                f"Move the {x} two centimeters to the right",
                "scene_edit",
            ),
            (f"把{s}移到{d}旁边", f"Reposition the {x} beside the {y}", "scene_edit"),
            (
                f"把{s}排到{d}周围形成圆圈",
                f"Arrange the {x}s in a ring around the {y}",
                "scene_layout",
            ),
            (f"让这些{d}排成两列", f"Line the {y}s up in two columns", "scene_layout"),
            (f"{s}能放进{b}吗", f"Can the {x} fit in the {bx}?", "scene_query"),
            (f"{d}旁边是不是放了{s}", f"Is the {x} beside the {y}?", "scene_query"),
            (f"别把{s}放在{d}上", f"Do not put the {x} on the {y}", None),
            (
                f"把{s}和{d}都放进{b}",
                f"Put the {x} and the {y} in the {bx}",
                "robot_task",
            ),
            (
                f"先打开{b}然后把{s}放进去",
                f"Open the {bx}, then place the {x} inside",
                "robot_task",
            ),
            (f"改成把它放在{d}后方", f"Put it behind the {y} instead", None),
            (f"拿起{s}再关上{b}", f"Pick up the {x} then close the {bx}", "robot_task"),
        ]:
            pair("standard", k, z, e)
    return records


def training():
    task = read(R / "classification/train.json")["samples"]
    domain = corpus()
    for text, y, k in augment():
        if text in task and task[text] != y:
            raise ValueError("task conflict")
        task[text] = y
        if k:
            if text in domain and domain[text] != k:
                raise ValueError("domain conflict")
            domain[text] = k
    probes = [r["text"] for split in ("eval", "negative") for r in rows(split)] + [
        h["text"] for h in read(OUT / "audit/holdout.json")
    ]
    overlaps = sorted(
        {key(t) for t in set(task) | set(domain)} & {key(t) for t in probes}
    )
    if overlaps:
        raise ValueError(overlaps)
    freeze(
        ROOT / "samples.json",
        {"task": task, "domain": domain, "cross_split_overlap": overlaps},
    )
    return task, domain


def train():
    task, domain = training()
    with httpx.Client(timeout=150, trust_env=False) as c:
        for v, name in enumerate(("truth", "vision")):
            original = originals(c, bool(v))
            original.update(batch(c, [x for x in task if x not in original], bool(v)))
            for data, n, kwargs in [
                (
                    task,
                    name,
                    {
                        "labels": TASK_LABELS,
                        "ridge": 0.07,
                        "template_sha": template_sha(v),
                    },
                )
            ] + ([] if v else [(domain, "domain", {"ridge": 1.0})]):
                path = ROOT / (n + ".npz")
                if path.exists():
                    continue
                matrix = np.stack([original[x] for x in data])
                meta = fit(data, matrix, MODEL, path, **kwargs)
                meta.update(
                    classes=Counter(data.values()), sha256=digest(path.read_bytes())
                )
                freeze(ROOT / (n + ".json"), meta)
                print(n, meta, flush=True)


class Branch:
    """Return a single readout per request. Use visual template only for vision."""

    def __init__(self):
        self.domain = RouteReadout(ROOT / "domain.npz", MODEL)
        self.weights = {
            bool(v): RouteReadout(
                ROOT / (n + ".npz"),
                MODEL,
                labels=TASK_LABELS,
                template_sha=template_sha(v),
            )
            for v, n in enumerate(("truth", "vision"))
        }
        self.client = httpx.Client(trust_env=False, timeout=20)

    def decode(self, x, text, visual, original=None):
        weights = (
            original.weights[visual, "single"] if original else self.weights[visual]
        )
        domain = None if visual else (original or self).domain
        g = classify(x, weights, 0.12, domain, 0.30)[0]
        g["authorized"], g["guard"] = protect(g["task"], text, visual)
        return g

    def probe(self, text, visual):
        t = time.perf_counter()
        x = vector(self.client, visual, [text])
        t1 = time.perf_counter()
        info = self.decode(x, text, visual)
        info.update(
            embedding_ms=(t1 - t) * 1000, head_ms=(time.perf_counter() - t1) * 1000
        )
        return {"single": info}


def probe():
    b = Branch()
    orig = Heads()
    for split in ["dev", "eval", "negative", "holdout"]:
        tests = rows(split) if split != "holdout" else read(OUT / "audit/holdout.json")
        for v, name in enumerate(("truth", "vision")):
            for c in tests:
                f = ROOT / split / name / (c["id"] + ".json")
                if f.exists():
                    assert c["text"] == read(f)["text"]
                    continue
                text = c["text"]
                t = time.perf_counter()
                vec = vector(b.client, bool(v), [text])
                ms = 1000 * (time.perf_counter() - t)
                save(
                    f,
                    {
                        "text": text,
                        "embedding_ms": ms,
                        "new": b.decode(vec, text, bool(v)),
                        "original": b.decode(vec, text, bool(v), orig),
                    },
                )
            print(split, name, len(tests), flush=True)
    orig.client.close()
    b.client.close()


if __name__ == "__main__":
    for req in sys.argv[1:]:
        {"train": train, "probe": probe}[req]()
