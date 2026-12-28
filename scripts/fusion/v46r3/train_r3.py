"""Train only the edit readout. No evaluation files or OLS instance information."""

from collections import Counter

import numpy as np
import httpx
from fit_router import fit
from fit46 import TRAIN, vectors, families
from paths46 import B, C, MODEL, ROOT, read, freeze, digest
from train_r2 import extend

LABELS = ("add", "remove", "update_properties", "move", "standard")
TRAINED = ROOT / "round3/training"


def training():
    # R2 put single movements in 'standard'. Re-annotate the edit-domain
    # movement families from the training generator, retaining its negatives.
    labels = read(ROOT / "round2/training/labels.json").copy()
    for sentence, operation, domain in families():
        if (
            domain == "scene_edit"
            and operation == "standard"
            and any(w in sentence for w in ("移动到", "挪到", "移到", "Move the ", "Shift the "))
        ):
            labels[sentence] = "move"
    for i, spec in enumerate(TRAIN):
        a, b, x, y = spec.split()
        c, u = [("紫", "purple"), ("粉", "pink"), ("蓝", "blue"), ("橙", "orange"), ("棕", "brown")][
            i % 5
        ]
        d = ["白", "绿", "黄", "黑"][i % 4]
        z, h = [("左", "left"), ("右", "right"), ("后", "back"), ("前", "front")][i % 4]
        corner, en = [
            ("右上", "upper right"),
            ("左后", "back left"),
            ("右后", "back right"),
            ("左前", "front left"),
        ][(i // 2) % 4]
        line = ["桌面", "工作台", "台面", "桌子"][i % 4]
        k = ["个", "件", "只", "枚", "颗", "根", "块", "把"][i % 8]
        side = ["边", "侧", "方", "面"][i // 5]
        pre = ["帮忙", "麻烦你", "请", "劳驾", "我想"][i % 5]
        first = ["先", "再", "先", ""][i % 4]
        m = 11 + 2 * i
        verb = ["移动", "挪", "移", "平移", "挪动"][i % 5]
        rel = ["to the left of", "to the right of", "behind", "in front of"][i % 4]
        insert = ["加", "添", "增加", "新增", "添加"][i % 5]
        for s in (f"先把{a}挪到{b}{z}方", f"把{a}再移到桌面{z}侧"):
            if s in labels:
                labels[s] = "move"
        groups = {
            "move": [
                f"{pre}把{a}从原位{verb}到{line}{corner}角",
                f"把{a}移到{line}正中",
                f"{a}挪到{b}{z}{side}吧",
                f"把{c}色的{a}移动到{b}旁边",
                f"请把{a}往{z}移{m}cm",
                f"将{a}平移到{line}{z}边去",
                f"{pre}把{a}往{z}挪{m}毫米，谢谢",
                f"在世界坐标系里把{a}移至 x={m}mm y=-{m + 4}mm",
                f"{a}，麻烦挪到{d}色的{b}侧面",
                f"将{c}色{a}移至{line}{z}半部",
                f"把{a}移到{b}{z}边，中心距离{m}厘米",
                f"把{a}挪到{b}的{z}侧，空出{m}mm",
                f"把{z}边的{a}移到{line}中间",
                f"把{a}往{line}正中央挪一下",
                f"请将{a}移至{b}附近",
                f"移动{a}到{line}的{corner}角",
                f"可以帮我把{a}移到{b}{z}边吗？",
                f"Move my {x} to the {en} corner of the desk.",
                f"Shift the {u} {x} {rel} the {y}, please.",
                f"Slide the {x} {m} cm {h}.",
                f"Could you move the {x} next to the {y}?",
                f"Move the {x} to world y={m + 1} mm, x=-{m} mm.",
                f"Move the {x} to the center of the worktop.",
            ],
            "add": [
                f"{pre}在{line}{z}方{first}{insert}一{k}{c}色{a}吧",
                f"{line}{corner}角，给我{insert}一{k}{a}",
                f"我想在{line}{z}半区{insert}{k}{a}",
                f"往{line}{z}边{first}加个{a}，谢谢你",
                f"能麻烦您在{b}的{z}{side}加个{a}吗？",
                f"{insert}一{k}{a}到{d}色的{b}{z}{side}",
                f"在{line}中心添加一个{c}{a}",
                f"{pre}在{line}中间放一{k}新的{a}吧",
                f"加个新的{a}，位置在{line}{corner}角",
                f"{z}边再来一个新的{a}",
                f"{insert}{k}{a}，放在{line}{z}{side}",
                f"在世界坐标系X=-{m}mm Y={m + 7}mm新建一{k}{a}",
                f"在{b}{z}边{insert}{k}{a}，两者中心相距{m}厘米",
                f"紧挨着{b}的{z}侧增加一{k}{a}",
                f"在{b}的{z}方{m}cm处添加一个{a}",
                f"Create a new {x} at world x={m}mm, y={m + 3}mm.",
                f"Please add a {u} {x} {rel} the {y}, {m} cm apart.",
                f"Could you add an {x} {rel} the {y}, please?",
                f"First insert one {x} near the {y}.",
            ],
            "update_properties": [
                f"{a}换{c}色就行",
                f"给我把{a}改{c}吧",
                f"请把离{b}最远的{a}涂成{c}色。",
                f"{pre}把离{b}最近的{a}换成{c}色",
                f"把{a}里{d}色的那{k}改为{c}色",
                f"Recolor the {x} nearest the {y} {u}, thanks.",
            ],
            "remove": [
                f"帮我删一下{z}边这{k}{a}",
                f"删掉离{b}最近的{a}",
                f"{pre}把{d}色那{k}{a}去掉，谢谢",
                f"Could you delete just the {u} {x}?",
            ],
            "standard": [
                f"用机器人把{a}挪到{b}的{z}边",
                f"先把{a}移到{line}，再添加一个{b}",
                f"把{a}和{b}移到{line}旁边",
                f"别把{a}移到{b}{z}侧",
                f"请查一下{a}是往{z}挪了吗",
                f"将刚生成的那个挪到{line}{corner}角",
                f"把{a}放在{b}{z}边",
                f"有个{a}已被移到{line}{z}边",
                f"把{a}换成另一个{b}",
                f"要是{a}在{b}{z}边就移除",
                f"放个{a}到{line}{z}侧",
                f"把所有{a}移动到{b}的{z}方",
                f"Move both {x}s to the {h}.",
                f"Move the {x} and change its color to {u}.",
                f"Use the robot to move the {x} {rel} the {y}.",
                f"Don't move the {x}.",
                f"Has the {x} moved {h}?",
            ],
        }
        for label, phrases in groups.items():
            for phrase in phrases:
                if labels.setdefault(phrase, label) != label:
                    raise ValueError(phrase)
    return labels


def main():
    old = read(ROOT / "round2/training/labels.json")
    labels = training()
    TRAINED.mkdir(exist_ok=True, parents=True)
    freeze(TRAINED / "labels.json", labels)
    with httpx.Client(trust_env=False, timeout=60) as client:
        pool = vectors(client, read(B / "heads/training.json"), list(read(C / "training.json")["domain"]))
        extend(client, pool, read(C / "edited_training.json"))
        extend(client, pool, old)
        extend(client, pool, labels)
    path = TRAINED / "edit.npz"
    if path.exists():
        raise FileExistsError(path)
    meta = fit(
        labels,
        np.stack([pool[x] for x in labels]),
        MODEL,
        path,
        labels=LABELS,
        ridge=read(C / "edit.json")["ridge"],
    )
    meta.update(
        counts=dict(Counter(labels.values())),
        sha256=digest(path.read_bytes()),
        migrated=sum(labels[x] != v for x, v in old.items()),
        parent=read(ROOT / "round2/training/edit.json")["sha256"],
    )
    freeze(TRAINED / "edit.json", meta)
    print(meta, flush=True)


if __name__ == "__main__":
    main()
