"""Train the two simulation readouts. No access to scored cases or to a controller."""

import re
import httpx
import numpy as np
from collections import Counter
from paths46 import MODEL, EMBED, B, C, OLD, LABELS_EDIT, read, save, digest, freeze
from fit_router import fit, corpus
from robot_agent_brain.models.route_readout import LABELS, request, features
from transfer.features import ROOT as OLD2
from shared45 import R

# Training vocabulary is intentionally outside the benchmark's scene families.
TRAIN = """扇叶 轴承 impeller bearing
电阻 电路板 resistor circuit-board
导线 插座 wire jack
门闩 垫圈 latch washer
线圈 卡扣 coil buckle
软管 阀门 hose valve
纽扣 针垫 button pincushion
螺帽 垫片 nut gasket
粉笔 黑板 chalk blackboard
卡片 打孔器 card punch
印章 印台 stamp inkpad
砂纸 木条 abrasive plank
灯泡 底座 bulb base
齿条 卷尺 rack ruler
钻头 扳手 bit wrench
门卡 读卡器 keycard reader
砝码 天平 weight balance
毛刷 漆桶 brush paint-can
量筒 滴管 cylinder pipette
滑轮 绳子 pulley rope""".splitlines()


def families():
    for i, row in enumerate(TRAIN):
        a, b, x, y = row.split()
        c, d = [("橙", "紫"), ("白", "黄"), ("黑", "灰"), ("粉", "棕")][i % 4]
        l, r = [("左", "右"), ("前", "后"), ("右", "左"), ("后", "前")][i % 4]
        h, g = [("right", "left"), ("front", "back"), ("left", "right"), ("back", "front")][i % 4]
        u, v = [("orange", "purple"), ("green", "red"), ("black", "gray"), ("white", "pink")][i % 4]
        col = f"#{i * 383795 + 15931:06X}"
        # Fixed families are balanced across language, order and polarity.
        for label, patterns in {
            "add": [
                f"新增一个{a}",
                f"请在桌面{l}侧添加一件{a}",
                f"帮我往桌上加个{c}色的{a}",
                f"创建一个{d}色{a}放在桌面中间",
                f"在{b}{r}边添一个{a}",
                f"把一件{a}加到台面{l}方",
                f"给桌上添加{a}",
                f"桌面的{l}边增加一个{c}色{a}",
                f"在{d}色{b}的{r}侧新增一个{c}色的{a}",
                f"增加一件{a}，放在{b}旁边",
                f"生成一件{c}色{a}",
                f"Add one {x} to the table",
                f"Create a {u} {x} beside the {y}.",
                f"On the {h} of the desk add a {x}.",
                f"Insert a new {v} {x}",
                f"Please add a {x} to the {h} of the {u} {y}",
            ],
            "remove": [
                f"移除{a}",
                f"把那个{c}色的{a}删掉",
                f"桌子{r}边那件{a}删掉",
                f"去掉{b}旁的{a}",
                f"请删除{c}色{a}",
                f"删去桌上那个{a}",
                f"麻烦把{l}边的{d}色{a}移除",
                f"清除这个{a}",
                f"在场景里删掉一个{a}",
                f"请直接删了{a}",
                f"Remove the {v} {x}",
                f"Delete the {x} on the {h}.",
                f"Erase the {h} {u} {x}",
                f"From the table, remove the {x}.",
                f"Please delete one {x}.",
            ],
            "update_properties": [
                f"将{a}的颜色调整为{c}色",
                f"把{c}色的{a}改成{d}色",
                f"把{r}方的{a}涂成{c}色",
                f"{a}换成{d}色",
                f"给{a}改个{c}色",
                f"把{a}颜色设置成{col}",
                f"{a}改成{col}",
                f"给桌上的{a}上{c}色",
                f"将{l}边的{a}改为{d}色",
                f"把{a}刷成{c}色",
                f"把{a}变成{d}色",
                f"Recolor the {x} {u}",
                f"Change the {v} {x} to {u}.",
                f"Paint the {x} on the {h} {v}",
                f"Set the {x}'s color to {col}",
                f"Make the {x} {u}.",
            ],
            "standard": [
                f"把{a}改成{b}",
                f"把{a}向{r}平移一点",
                f"将{a}放大一倍",
                f"加三个{a}",
                f"删掉所有{a}",
                f"别删除{a}",
                f"把{a}和{b}都改成{d}色",
                f"把它改为{c}色",
                f"再补一个",
                f"把刚才的{a}删了",
                f"先增加{a}再改变它的颜色",
                f"把{a}替换为{d}色的{b}",
                f"把{a}移动到{b}的{r}边",
                f"Add two {x}s and a {y}",
                f"Delete both {x}s",
                f"Do not remove the {x}",
                f"Replace the {x} with a {u} {y}",
                f"Change its color to {v}",
                f"Move the {x} in front of the {y}",
            ],
        }.items():
            for t in patterns:
                yield t, label, "scene_edit"
        for label, prompts in {
            "scene_edit": [
                f"把{a}挪到{b}的{l}边",
                f"麻烦把{c}色{a}移到{d}色{b}附近",
                f"把{r}边的{a}移到{l}边的{a}后方",
                f"Move the {x} next to the {y}",
                f"Shift the {x} to the {h} of the {y}",
            ],
            "robot_task": [
                f"请用机械臂把{a}挪到{b}{r}侧",
                f"用{l}臂把{a}移到{b}{r}面",
                f"把{a}放到{b}的{l}面",
                f"把{a}放进{b}",
                f"请让机器人把{a}摆成一排",
                f"拿起{c}色的{a}",
                f"用手臂把{a}移动到{b}旁边",
                f"Use the left arm to move the {x} to the {y}",
                f"Put the {u} {x} on the {y}",
                f"Pick up the {x}",
                f"Set the {x} next to the {y}.",
            ],
            "scene_layout": [f"把{a}摆成三角形", f"用{a}排成一列", f"Arrange the {x}s in two rows"],
            "scene_query": [
                f"{a}是{c}色吗",
                f"已经删掉{a}了吗",
                f"加了几个{a}",
                f"Did you remove the {x}?",
                f"What color is the {x}?",
            ],
        }.items():
            for t in prompts:
                yield t, "standard", label


def prepare():
    base = read(B / "heads/training.json")
    domain = base["domain"].copy()
    # Offline label migration. This code is never imported in the inference path.
    changed = {}
    for t, label in list(domain.items()):
        if label != "robot_task":
            continue
        if re.search(r"移到|挪到|移动|挪至|移至|\b(?:move|shift)\b", t, re.I) and not re.search(
            r"机器人|机械|手|抓|拿|臂|夹爪|搬运|夹取|移动底座|回位|开关|把手|\b(?:arm|gripper|robot|hand|pick|lift|home|grasp|grab|place)\b",
            t,
            re.I,
        ):
            changed[t] = "scene_edit"
    domain.update(changed)
    labels = {}
    for t, key, area in families():
        if labels.setdefault(t, key) != key:
            raise AssertionError(t)
        domain[t] = area
    freeze(C / "migration.json", changed)
    freeze(C / "training.json", {"domain": domain, "edit": labels})
    return base, domain, labels


def vectors(c, base, texts):
    prior = [*base["task"], *base["domain"]]
    groups = [
        list(read(R / "classification/round1/train.json")["samples"]),
        list(read(R / "classification/train.json")["samples"]),
        list(corpus()),
        list(read(OLD2 / "samples.json")["task"]),
        list(dict.fromkeys(prior)),
        texts,
    ]
    pool = {}
    for group in groups:
        values = [t for t in group if t not in pool]
        for j in range(0, len(values), 16):
            q = values[j : j + 16]
            req = request(MODEL, q)
            key = digest(req) + ".npy"
            paths = [z / "features" / key for z in (R / "classification", OLD2, OLD / "classification", C)]
            found = next((p for p in paths if p.is_file()), None)
            if found:
                v = np.load(found, allow_pickle=False)
            else:
                response = c.post(EMBED + "/embeddings", json=req).raise_for_status().json()
                v = features(response, MODEL, len(q))
                path = paths[-1]
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.with_suffix(".tmp").open("wb") as f:
                    np.save(f, v, allow_pickle=False)
                path.with_suffix(".tmp").replace(path)
            if v.shape != (len(q), 1024) or not np.isfinite(v).all():
                raise ValueError(key)
            pool.update(zip(q, v, strict=True))
            if j % 320 == 0:
                print("features", len(pool), flush=True)
    return pool


if __name__ == "__main__":
    base, domain, labels = prepare()
    print("train", Counter(domain.values()), Counter(labels.values()), flush=True)
    with httpx.Client(timeout=90, trust_env=False) as c:
        matrix = vectors(c, base, list(domain))
    for name, samples, classes, ridge in (
        ("edit", labels, LABELS_EDIT, 0.3),
        ("domain", domain, LABELS, 1.0),
    ):
        out = C / (name + ".npz")
        meta = fit(samples, np.stack([matrix[t] for t in samples]), MODEL, out, labels=classes, ridge=ridge)
        save(
            out.with_suffix(".json"),
            dict(meta, sha256=digest(out.read_bytes()), counts=dict(Counter(samples.values()))),
        )
        print("fitted", name, flush=True)
