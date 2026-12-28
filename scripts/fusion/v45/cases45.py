"""Freeze V4.5 evidence and labels, independent of any candidate output.

The vision adapters only get the RGB frame. All object tables and regions
here are evaluation references, except for the sim_truth planner.
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V4 = ROOT / "var/fusion-v4/20261222-194805"
AUDIT = ROOT.parent / "robot_agent_real/runs/decomposition_audit/20261216-174720/data"


def o(i, kind, label, box, color=None, *aliases, **attrs):
    out = {
        "id": i,
        "kind": kind,
        "label": label,
        "bbox_2d": box,
        "aliases": list(aliases),
    }
    if color:
        out["color"] = color
    return {**out, **attrs}


def table(box=None):
    return o(
        1,
        "table",
        "桌子",
        box or [104, 198, 898, 811],
        "brown",
        "桌面",
        "台面",
        "desk",
        "tabletop",
        support="surface",
    )


def apple(box, i=7):
    return o(i, "apple", "苹果", box, "red")


def banana(box, color="yellow"):
    return o(8, "banana", "香蕉", box, color)


def tray(i, box):
    return o(i, "tray", "托盘", box, None, "盘子", support="surface")


def sim(n, obs):
    p = V4 / "sim_vision" / f"{n:02}"
    f = Path(json.loads((p / "input.json").read_text())["image"])
    assert f.read_bytes() == (p / "original.rgb").read_bytes()
    return simframe(f, obs)


def simframe(f, obs):
    scene = f.with_name("scene.json")
    data = json.loads(scene.read_text())
    names = {
        x["object_id_in_scene"]: x["object_name_in_scene"] for x in data["objects"]
    }
    assert {x["id"] for x in obs} <= names.keys()
    return {
        "image": str(f),
        "scene_path": str(scene),
        "scene_id": data["scene_id"],
        "scene_names": {x["id"]: names[x["id"]] for x in obs},
        "arms": data["scene_config"]["arm_count"],
        "objects": obs,
    }


def photo(n, obs):
    path = (
        V4 / "real/audit" / f"{n:02}" / "original.rgb"
        if isinstance(n, int)
        else AUDIT / f"{n}.jpg"
    )
    assert path.exists(), path
    return {"image": str(path), "arms": 1, "objects": obs}


S = {
    7: sim(
        7,
        [
            table(),
            o(12, "basket", "篮子", [239, 252, 455, 540], "white", "篮筐", "筐子"),
            o(
                11,
                "cube",
                "魔方",
                [153, 608, 211, 665],
                None,
                "rubiks cube",
                "Rubik’s cube",
            ),
            o(10, "screwdriver", "螺丝刀", [278, 618, 418, 650], "black"),
            o(
                9,
                "marker",
                "记号笔",
                [455, 595, 540, 620],
                None,
                "白板笔",
                "马克笔",
                "笔",
                "pen",
            ),
            apple([593, 600, 648, 670]),
            banana([728, 610, 858, 675], "blue"),
            tray(13, [531, 285, 843, 560]),
        ],
    ),
    16: sim(
        16,
        [
            table(),
            apple([719, 463, 775, 533]),
            banana([568, 475, 693, 537]),
            o(9, "cube", "魔方", [481, 450, 520, 508], None, "rubiks cube"),
            o(11, "screwdriver", "螺丝刀", [281, 550, 421, 583], "black"),
            tray(52, [575, 180, 881, 448]),
        ],
    ),
    17: sim(
        17,
        [
            table(),
            o(
                15,
                "cup",
                "水杯",
                [336, 413, 401, 481],
                "white",
                "杯子",
                "马克杯",
                "mug",
            ),
            o(
                10,
                "bottle",
                "水瓶",
                [693, 418, 764, 493],
                None,
                "瓶子",
                "矿泉水",
                "water bottle",
            ),
        ],
    ),
}
for n in (23, 24):
    S[n] = sim(
        n,
        [
            table(),
            o(
                9,
                "drawer",
                "抽屉",
                [0, 0, 460, 667] if n == 23 else [0, 0, 451, 592],
                None,
                "抽屉柜",
                open_state="open" if n == 23 else "closed",
            ),
            o(
                8,
                "microwave",
                "微波炉",
                [519, 79, 965, 571],
                None,
                "微波炉门",
                "microwave oven",
                open_state="closed",
            ),
            apple([603, 589, 658, 689], 10),
        ],
    )
P = {
    3: photo(
        3,
        [
            table([0, 102, 1000, 1000]),
            o(6, "cup", "金属杯", [288, 502, 408, 688], None, "水杯", "杯子", "mug"),
            o(
                8,
                "bottle",
                "水瓶",
                [468, 435, 538, 656],
                None,
                "矿泉水",
                "瓶子",
                "water bottle",
            ),
        ],
    ),
    20: photo(
        20,
        [
            o(1, "drawer", "抽屉", [311, 183, 578, 618], open_state="open"),
            o(3, "pig", "小猪", [59, 428, 221, 598], "pink"),
        ],
    ),
    21: photo(
        21,
        [
            o(1, "drawer", "抽屉", [488, 162, 950, 765], open_state="closed"),
            o(3, "pig", "小猪", [88, 425, 210, 618], "pink"),
        ],
    ),
    25: photo(
        25,
        [
            o(
                1,
                "microwave",
                "微波炉",
                [0, 0, 938, 462],
                None,
                "微波炉门",
                open_state="closed",
            )
        ],
    ),
}
SOURCE = "PickUp"
PLACE = "PickAndPlace"


def make(prefix):
    rows = []

    def add(
        text,
        task,
        sim_id,
        si,
        real_id=None,
        ri=None,
        r=None,
        *,
        ar=None,
        region=None,
        layer=None,
        cat=None,
        why=None,
    ):
        def spec(s, d, window):
            out = {"s": s}
            if d:
                out.update(d=d, r=r, m="visual" if window else "relation")
            if layer:
                out.update(layer=layer)
            if ar:
                out.update(arm="arm" + str(ar))
            return out

        def mode(cases, key, ids):
            ev = cases.get(key, {})
            if key is None or ids is None:
                return {
                    "image": None,
                    "objects": [],
                    "arms": 1,
                    "expected": None,
                    "reason": why or "no_matched_photo",
                }
            window = region[0 if cases is S else 1] if region else None
            if task == "standard":
                return {**ev, "expected": {}}
            s, d = ids if isinstance(ids, tuple) else (ids, None)
            expected = spec(s, d, window)
            assert s in {x["id"] for x in ev["objects"]} and (
                d is None or d in {x["id"] for x in ev["objects"]}
            )
            if ar:
                assert ar <= ev["arms"]
            return {
                **ev,
                "expected": expected,
                **({"region": window} if window else {}),
            }

        a = mode(S, sim_id, si)
        rows.append(
            {
                "id": f"{prefix}{len(rows) + 1:03}",
                "text": text,
                "task": task,
                "category": cat or r or task,
                "lang": "zh" if re.search("[一-龥]", text) else "en",
                "modes": {
                    "sim_truth": a,
                    "sim_vision": a,
                    "real": mode(P, real_id, ri),
                },
            }
        )

    return rows, add


def dev():
    rows, a = make("D")
    a("用右手把苹果放进托盘里。", PLACE, 16, (7, 52), r="inside", ar=2)
    a("蓝色的香蕉请给我抓起来。", SOURCE, 7, 8)
    a(
        "Put the bottle behind the cup, please.",
        PLACE,
        17,
        (10, 15),
        3,
        (8, 6),
        "behind",
    )
    a("请把最上层抽屉拉出来。", "Open", 24, 9, layer=1)
    a("将水杯放在瓶子旁。", PLACE, 17, (15, 10), 3, (6, 8), "near")
    a("让左臂把香蕉放到魔方左边。", PLACE, 16, (8, 9), r="left", ar=1)
    a("抽屉，帮忙关上。", "Close", 23, 9, 20, 1)
    a(
        "把螺丝刀放到托盘的左上角。",
        PLACE,
        7,
        (10, 13),
        r="on",
        region=([536, 290, 686, 415], None),
    )
    a("Move the marker in front of the screw driver.", PLACE, 7, (9, 10), r="front")
    a("把苹果放到桌上。", PLACE, 16, (7, 1), r="on")
    a("请把蓝香蕉摆在记号笔右边。", PLACE, 7, (8, 9), r="right")
    a("拿起桌面上那把螺丝刀。", SOURCE, 16, 11)
    a("Would you open the microwave?", "Open", 24, 8, 25, 1)
    a("请帮忙把瓶子放在杯子旁边。", PLACE, 17, (10, 15), 3, (8, 6), "near")
    a("篮子里放进那个魔方。", PLACE, 7, (11, 12), r="inside")
    a("让右臂抓起托盘。", SOURCE, 16, 52, ar=2)
    a("帮我把白板笔放在蓝香蕉左边。", PLACE, 7, (9, 8), r="left")
    a("Slide the drawer shut.", "Close", 23, 9, 20, 1)
    a("苹果给我挪到香蕉后方吧。", PLACE, 16, (7, 8), r="behind")
    a(
        "让机械臂把螺丝刀移到托盘中间那一块。",
        PLACE,
        16,
        (11, 52),
        r="on",
        region=([649, 242, 814, 372], None),
    )
    a("Put the red apple in the white basket.", PLACE, 7, (7, 12), r="inside")
    a("靠右手拿瓶子。", SOURCE, 17, 10, ar=2)
    a("把魔方放在苹果边上。", PLACE, 16, (9, 7), r="near")
    a("麻烦你帮忙打开抽屉柜。", "Open", 24, 9)
    a("将香蕉放在托盘上。", PLACE, 16, (8, 52), r="on")
    a("Grab the white mug with the left arm.", SOURCE, 17, 15, ar=1)
    a(
        "请把魔方放到桌子后沿中间一带。",
        PLACE,
        7,
        (11, 1),
        r="on",
        region=([431, 208, 557, 263], None),
    )
    a("打开一下抽屉。", "Open", 24, 9, 21, 1)
    a("水杯麻烦放在水瓶前边。", PLACE, 17, (15, 10), 3, (6, 8), "front")
    a("帮忙把最上层抽屉关好。", "Close", 23, 9, layer=1)
    return rows


def freeze(folder, split, rows):
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / (split + ".jsonl")
    payload = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
    assert not dest.exists() or dest.read_text() == payload, "frozen split changed"
    if not dest.exists():
        dest.write_text(payload)
    print(
        split,
        len(rows),
        Counter(x["category"] for x in rows),
        Counter(x["lang"] for x in rows),
    )


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    freeze(folder, "dev", dev())
