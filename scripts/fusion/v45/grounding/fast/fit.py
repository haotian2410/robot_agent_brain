"""Train on task families from bench work, crafts and packaging.

No scored sentence is used for fitting or threshold selection. The overlap check is
fail-closed. Each of the two input templates keeps its own embedding cache.
"""

import sys
import time
from collections import Counter

import httpx
import numpy as np
from fit_router import fit
from heads45 import MODEL, TASK_LABELS, embedding_request, key, template_sha, vector
from shared45 import R, digest, freeze, read
from transfer.features import ROOT as OLD

from grounding.workspace import ROOT

BASE = ROOT / "classification"
WEIGHTS = BASE / "balanced"
# Changing the objects as well as the utterances keeps the readout independent
# of the tabletop fixtures. These words are not added to the runtime lexicon.
PAIRS = """铜环 砂纸 brass-ring sandpaper
锡丝 烙铁 wire iron
布样 图纸 swatch pattern
扇叶 马达 blade motor
钢珠 气缸 ball-bearing cylinder
卡扣 背带 clasp strap
电芯 充电座 cell charger
墨盒 标签机 cartridge printer
书签 明信片 bookmark postcard
旋钮 面板 knob panel
磁片 线轴 magnet bobbin
喷嘴 软管 nozzle hose
垫圈 铆钉 washer rivet
布轮 滑块 buffing-wheel slider
标签纸 胶带 label tape
粉笔 板擦 chalk eraser
螺母 垫圈 nut washer
皮条 缝纫机 leather-strip sewing-machine
打样板 模具 template die
棋子 棋盘 game-piece board""".splitlines()
DIRECTIONS = [
    ("右方", "to the right of"),
    ("左侧", "to the left of"),
    ("前面", "in front of"),
    ("后边", "behind"),
    ("边上", "beside"),
    ("旁边", "next to"),
    ("上面", "on top of"),
    ("后方", "behind"),
]
MOVE = "PickAndPlace"
ROBOT = "robot_task"


def additions():
    for i, line in enumerate(PAIRS):
        x, y, en, ref = line.replace("-", "_").split()
        en, ref = en.replace("_", " "), ref.replace("_", " ")
        zh, direction = DIRECTIONS[i % len(DIRECTIONS)]
        a, b = [("左", "left"), ("右", "right")][i % 2]
        other, peer = [("右", "right"), ("左", "left")][i % 2]
        col, hue = [("白色", "white"), ("蓝色", "blue"), ("紫色", "purple")][i % 3]
        table, work = [("工作台", "bench"), ("操作台", "work surface")][i % 2]
        # Sample families independently of nouns, direction, hand and language.
        positives = [
            (f"将{x}挪至{y}{zh}", f"Shift the {en} {direction} the {ref}."),
            (
                f"请帮忙把{x}挪到{y}的{zh}",
                f"Move the {en} {direction} the {ref} please",
            ),
            (f"{x}就搁在{y}{zh}吧", f"Leave the {en} {direction} the {ref}."),
            (f"{x}就摆{y}的{zh}就行", f"Set the {en} {direction} the {ref} for me."),
            (
                f"把{a}边的{x}移到{other}边那个{x}的{zh}",
                f"Move the {b} {en} {direction} the {peer} {en}",
            ),
            (
                f"让{a}臂把{x}移到{y}{zh}",
                f"Using the {b} arm, move the {en} {direction} the {ref}.",
            ),
            (
                f"{a}手把{col}{x}移至{y}{zh}",
                f"Use the {b} hand to transfer the {hue} {en} {direction} the {ref}.",
            ),
            (
                f"最{a}边的{x}麻烦摆在另一件的{zh}",
                f"Place the {b}most {en} {direction} the other one",
            ),
            (
                f"帮忙把上层的{col}{x}取下来放到{table}上面",
                f"Take the upper {hue} {en} down and leave it on the {work}.",
            ),
            (
                f"请把{x}拿起来搁到{y}{zh}",
                f"Pick the {en} up and set it {direction} the {ref}",
            ),
            (
                f"拿下{col}{x}放到{table}上",
                f"Lift the {hue} {en} off and put it on the {work}",
            ),
            (
                f"用{a}手把{x}放进已打开的收件箱",
                f"Put the {en} into the open case with your {b} hand",
            ),
            (
                f"{a}边的{x}叠在{other}边的{x}上",
                f"Stack the {b} {en} on the {peer} one.",
            ),
            (
                f"把{a}侧那件{x}移到另一件{x}{zh}",
                f"Set the {en} on the {b} {direction} the other {en}.",
            ),
        ]
        for j, (z, e) in enumerate(positives):
            if (i + j * 3) % 5:
                yield z, MOVE, ROBOT
                yield e, MOVE, ROBOT
        # Minimal contrast in predicates, quantity, scope and speech act.
        contrasts = [
            (
                f"{a}臂只用拿起{x}",
                f"Just pick up the {en} with the {b} arm",
                "PickUp",
                ROBOT,
            ),
            (
                f"取下{col}{x}拿好",
                f"Take the {hue} {en} off the {work} and hold it",
                "PickUp",
                ROBOT,
            ),
            (
                f"在场景中新增{x}放在{y}{zh}",
                f"Add a new {en} {direction} the {ref}",
                "standard",
                "scene_edit",
            ),
            (
                f"用编辑器将{x}移到{y}{zh}",
                f"Use the editor to reposition the {en} {direction} the {ref}",
                "standard",
                "scene_edit",
            ),
            (f"把{x}直接改成{col}", f"Set the {en} to {hue}", "standard", "scene_edit"),
            (
                f"把{x}向{a}移动一点",
                f"Shift the {en} a little to the {b}",
                "standard",
                "scene_edit",
            ),
            (
                f"把{x}移到画面{a}上角",
                f"Reposition the {en} at the top {b} of the scene",
                "standard",
                "scene_edit",
            ),
            (
                f"拿{x}和{y}摆成直线",
                f"Arrange the {en} and the {ref} in a line",
                "standard",
                "scene_layout",
            ),
            (
                f"把全部{x}叠成一摞",
                f"Stack all the {en}s in a pile",
                "standard",
                "scene_layout",
            ),
            (
                f"能把{x}放在{y}{zh}吗",
                f"Can I put the {en} {direction} the {ref}?",
                "standard",
                "scene_query",
            ),
            (
                f"{x}是不是放在{y}{zh}",
                f"Is the {en} placed {direction} the {ref}?",
                "standard",
                "scene_query",
            ),
            (
                f"{x}和{y}都装进包装盒",
                f"Move both the {en} and {ref} into the crate",
                "standard",
                ROBOT,
            ),
            (
                f"把{x}放在{y}{zh}还要拿起夹子",
                f"Set the {en} {direction} the {ref}, then lift the clamp",
                "standard",
                ROBOT,
            ),
            (
                f"先把{x}放好再把{y}交给我",
                f"Put the {en} down and hand me the {ref}",
                "standard",
                ROBOT,
            ),
            (
                f"把{x}放在{y}{zh}再把{y}拿起来",
                f"Move the {en} {direction} the {ref} and lift the {ref}",
                "standard",
                ROBOT,
            ),
            (
                f"别用{a}手把{x}放到{y}{zh}",
                f"Don't move the {en} {direction} the {ref}",
                "standard",
                None,
            ),
            (
                f"{x}本来就摆在{y}{zh}",
                f"The {en} is already {direction} the {ref}",
                "standard",
                None,
            ),
            (
                f"如果有空位就把{x}搁在{y}{zh}",
                f"If there is room leave the {en} {direction} the {ref}",
                "standard",
                None,
            ),
            (
                f"换成另一个{x}放到{y}{zh}",
                f"Place the other {en} {direction} the {ref} instead",
                "standard",
                None,
            ),
        ]
        for j, (z, e, k, d) in enumerate(contrasts):
            if (i + 2 * j) % 3:
                yield z, k, d
                yield e, k, d


def contrastive():
    """Independent variations in speech register, arm, verb and destination.

    Mix bare two-entity transfers with explicit editing, coordinate shifts,
    changes to a group and recollections. The extra data trains only the
    readout. There is no vocabulary lookup in the runtime router.
    """
    examples = [
        ("吸盘", "手柄", "suction cup", "handle"),
        ("螺钉", "绞盘", "screw", "winch"),
        ("积木条", "橡胶板", "rod", "rubber mat"),
        ("线圈", "电池座", "coil", "battery holder"),
        ("抹布", "皂盒", "cloth", "soap dish"),
        ("纽扣", "布料", "button", "fabric"),
        ("塑料袋", "胶水", "pouch", "glue"),
        ("锤子", "木板", "hammer", "board"),
        ("连杆", "支撑座", "lever", "base"),
        ("毛刷", "量筒", "brush", "cylinder"),
        ("拼图", "纸张", "puzzle piece", "sheet"),
        ("扬声器", "收音机", "speaker", "radio"),
    ]
    for i, (a, b, x, y) in enumerate(examples):
        w, hand = (("左", "left"), ("右", "right"))[i % 2]
        color, hue = (("灰色", "gray"), ("紫色", "purple"), ("蓝色", "blue"))[i % 3]
        for j, (d, loc) in enumerate(DIRECTIONS):
            if (i + j) % 2:
                continue
            z = ("请", "帮忙", "麻烦", "", "请你", "给我", "用" + w + "手", "")[j]
            v = ("移到", "摆在", "移到", "挪到", "移到", "摆在", "挪到", "移到")[j]
            for text in (
                f"{z}把{a}{v}{b}{d}",
                f"{color}{a}就{v}{b}{d}",
                f"Move the {hue} {x} {loc} the {y}.",
            ):
                yield text, MOVE, ROBOT
        for text in (
            f"将{a}拿下来放到平台上",
            f"把{color}{a}取下放在{b}上方",
            f"把{a}拿起搁在{b}前方",
            f"把{w}边的{a}移到另一件的旁边",
            f"{a}摆在{b}右面吧",
            f"请把{a}放到{b}后边去",
            f"Set the {x} {DIRECTIONS[i % 8][1]} the {y} for me",
        ):
            yield text, MOVE, ROBOT
        for text in (
            f"场景里把{a}移到{b}周围",
            f"不用机械臂把{a}挪到{b}前面",
            f"把{a}平移到{b}后面",
            f"将{a}移动到{b}的右边",
            f"把{a}移到桌角",
            f"Move the {x} on screen {DIRECTIONS[i % 8][1]} the {y}.",
        ):
            yield text, "standard", "scene_edit"
        for text in (
            f"我把{a}挪到{b}旁边了",
            f"等会再把{a}放进{b}",
            f"将{a}放在{b}上之前先清理台面",
            f"只要灯亮就把{a}拿走",
            f"把{a}摆在{b}附近的话会怎么样",
            f"有空再把{a}放到{b}前方",
            f"Move all the {x}s {DIRECTIONS[i % 8][1]} the {y}.",
            f"Stack the {hue} parts on the white ones.",
            f"Please place the {x} on the {y} only if I confirm.",
        ):
            yield text, "standard", None


def inputs(*, initial=False):
    prior = read(OLD / "samples.json")
    tasks = prior["task"]
    domains = prior["domain"]
    extra = list(additions())
    if not initial:
        # The legacy synthetic paired set classified free, relative
        # two-role transfers alongside object creation as edits. Replace
        # that synthetic edit subset with explicitly scoped pairs.
        from transfer.train import augment

        for text, _, scope in augment():
            if scope == "scene_edit":
                tasks.pop(text, None)
                domains.pop(text, None)
        extra.extend(contrastive())
    for t, y, d in extra:
        if tasks.setdefault(t, y) != y or (d and domains.setdefault(t, d) != d):
            raise ValueError("conflicting_annotation")
    frozen = read(ROOT / "inputs/manifest.json")
    scored = {
        key(c["text"])
        for group in frozen
        for c in read(ROOT / "inputs" / (group + ".json"))
    }
    overlap = scored & {key(t) for t in (tasks.keys() | domains.keys())}
    if overlap:
        raise ValueError(sorted(overlap))
    freeze(
        (BASE if initial else WEIGHTS) / "training.json",
        {"task": tasks, "domain": domains, "overlap": sorted(overlap)},
    )
    return tasks, domains


def build(client, visual, texts):
    """Read old caches only. Persist new features in this run's directory."""
    old = list(read(R / "classification/round1/train.json")["samples"])
    active = list(read(R / "classification/train.json")["samples"])
    from fit_router import corpus

    old2 = read(OLD / "samples.json")["task"]
    existing = {}
    for group in (old, active, [] if visual else list(corpus()), list(old2), texts):
        remaining = [k for k in group if k not in existing]
        for j in range(0, len(remaining), 16):
            q = remaining[j : j + 16]
            name = digest(embedding_request(MODEL, q, visual)) + ".npy"
            choices = [
                R / "classification/features" / name,
                OLD / "features" / name,
                BASE / "features" / name,
            ]
            file = next((p for p in choices if p.is_file()), None)
            if file:
                data = np.load(file, allow_pickle=False)
            else:
                data = vector(client, visual, q)
                file = choices[-1]
                file.parent.mkdir(parents=True, exist_ok=True)
                path = file.with_suffix(".tmp")
                with path.open("wb") as f:
                    np.save(f, data, allow_pickle=False)
                path.replace(file)
            if len(data) != len(q) or not np.isfinite(data).all():
                raise ValueError("bad_features")
            existing.update(zip(q, data, strict=True))
    return existing


def train(initial=False):
    tasks, domains = inputs(initial=initial)
    with httpx.Client(timeout=90, trust_env=False) as c:
        for visual, name in ((False, "truth"), (True, "vision")):
            texts = list(tasks) if visual else list(dict.fromkeys([*tasks, *domains]))
            start = time.monotonic()
            features = build(c, visual, texts)
            print(
                name,
                "features",
                len(texts),
                round(time.monotonic() - start, 1),
                flush=True,
            )
            heads = [
                (
                    name,
                    tasks,
                    dict(
                        labels=TASK_LABELS,
                        ridge=0.07,
                        template_sha=template_sha(visual),
                    ),
                )
            ]
            if not visual:
                heads.append(("domain", domains, dict(ridge=1.0)))
            for label, labels, options in heads:
                out = (BASE if initial else WEIGHTS) / (label + ".npz")
                if out.exists():
                    if not out.with_suffix(".json").exists() or read(
                        out.with_suffix(".json")
                    )["sha256"] != digest(out.read_bytes()):
                        raise ValueError("unexpected_weight")
                    continue
                mat = np.stack([features[x] for x in labels])
                meta = fit(labels, mat, MODEL, out, **options)
                meta.update(
                    sha256=digest(out.read_bytes()), classes=Counter(labels.values())
                )
                freeze(out.with_suffix(".json"), meta)
                print(label, meta, flush=True)


if __name__ == "__main__":
    train("--initial" in sys.argv)
