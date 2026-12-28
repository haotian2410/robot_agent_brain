"""Independent CPU checks for the single-task filler. No official trial inputs."""

import json
import statistics
import sys

from stanza_slots import StanzaSlots, _home


def sample(oid, kind, label, color, x, y, **kw):
    return dict(
        id=oid,
        kind=kind,
        label=label,
        color=color,
        bbox_2d=[x, y, x + 65, y + 64],
        **kw,
    )


TABLE = [
    sample(9, "puck", "圆片", "blue", 625, 610, aliases=["圆饼"]),
    sample(12, "puck", "圆片", "red", 160, 490, aliases=["圆饼"]),
    sample(71, "puck", "圆片", "red", 350, 580, aliases=["圆饼"]),
    sample(24, "spool", "线轴", "blue", 200, 250),
    sample(36, "spool", "线轴", "green", 600, 210),
    sample(8, "pouch", "布袋", "brown", 700, 100),
    sample(78, "rack", "架子", "white", 100, 100, support="multiple_surfaces"),
    sample(74, "hatch", "舱门", "gray", 810, 110, open_state="closed"),
]


def place(s, d, r, arm="arm1", **extras):
    return dict(s=s, d=d, r=r, arm=arm, m="relation", **extras)


CASES = [
    (
        "PickAndPlace",
        "用右手把左边的红色圆饼放到蓝色线轴右边。",
        place(12, 24, "right", "arm2"),
    ),
    (
        "PickAndPlace",
        "Put the rightmost red puck behind the green spool.",
        place(71, 36, "behind"),
    ),
    ("PickAndPlace", "把蓝色圆片放到左边的线轴旁边", place(9, 24, "near")),
    ("PickAndPlace", "将左边的线轴放到布袋前面", place(24, 8, "front")),
    ("PickAndPlace", "在布袋右边放一个蓝色圆片", place(9, 8, "right")),
    ("PickAndPlace", "把圆片放到布袋里", None),
    ("PickAndPlace", "把蓝色圆片放进布袋里", place(9, 8, "inside")),
    (
        "PickAndPlace",
        "Put the green spool in front of the pouch with your right arm",
        place(36, 8, "front", "arm2"),
    ),
    ("PickAndPlace", "Set the blue puck on top of the pouch", place(9, 8, "on")),
    ("PickAndPlace", "Place the puck to the left of the spool", None),
    (
        "PickAndPlace",
        "Put the blue puck on the second layer of the rack",
        {"s": 9, "d": 78, "arm": "arm1", "r": "on", "m": "visual", "layer": 2},
    ),
    (
        "PickAndPlace",
        "把布袋放在架子的第三层",
        {"s": 8, "d": 78, "arm": "arm1", "r": "on", "m": "visual", "layer": 3},
    ),
    (
        "PickAndPlace",
        "把布袋放到架子左上角",
        {"s": 8, "d": 78, "arm": "arm1", "r": "on", "m": "visual"},
    ),
    (
        "PickAndPlace",
        "Move the green spool next to the leftmost puck",
        place(36, 12, "near"),
    ),
    ("PickUp", "用右手拿起最前面的圆片", {"s": 9, "arm": "arm2"}),
    ("PickUp", "Pick up the leftmost red puck", {"s": 12, "arm": "arm1"}),
    ("Open", "用左臂打开舱门", {"s": 74, "arm": "arm1"}),
    (
        "Close",
        "Close the second hatch with your right hand",
        {"s": 74, "layer": 2, "arm": "arm2"},
    ),
    ("Open", "请把第二层舱门打开", {"s": 74, "arm": "arm1", "layer": 2}),
    ("PickUp", "把圆片都拿起来", None),
    ("PickUp", "拿起一个黄色的线轴", None),
    ("PickAndPlace", "把蓝色圆片拿起来再把它放到布袋里", None),
    ("PickAndPlace", "Do not put the blue puck behind the pouch.", None),
    ("PickAndPlace", "Put two green spools to the right of the pouch", None),
    ("PickAndPlace", "把绿色线轴放到布袋左边5厘米", None),
    ("PickAndPlace", "把绿色线轴和蓝色线轴放在布袋上", None),
    ("PickUp", "拿起它", None),
    (
        "PickAndPlace",
        "Move the puck on the left into the pouch",
        place(12, 8, "inside"),
    ),
    (
        "PickAndPlace",
        "Place the green spool to the left of the rightmost puck",
        place(36, 9, "left"),
    ),
    ("PickAndPlace", "放到布袋内的圆片和线轴", None),
]


def main():
    slots = StanzaSlots()
    rows = []
    print("loaded", slots.load_ms, flush=True)
    for epoch in range(3):
        for task, text, expected in CASES:
            result = slots.fill(task, text, TABLE, 2)
            if expected and expected.get("m") == "visual":
                expected = dict(expected, desc=text)
            ok = (
                (result.get("status") == "fallback")
                if expected is None
                else result == expected
            )
            if not ok and not epoch:
                print(task, text, expected, result, slots.trace, flush=True)
            rows.append(
                {
                    "epoch": epoch,
                    "task": task,
                    "text": text,
                    "expected": expected,
                    "actual": result,
                    "ok": ok,
                    "trace": slots.trace,
                }
            )
    summary = {
        "load_ms": slots.load_ms,
        "n": len(rows),
        "passed": sum(r["ok"] for r in rows),
    }
    for lang in ("zh-hans", "en"):
        ms = [r["trace"]["total_ms"] for r in rows if r["trace"]["lang"] == lang]
        summary[lang] = {
            "first_ms": ms[0],
            "warm_median_ms": statistics.median(ms[1:]),
            "warm_p95_ms": statistics.quantiles(ms[1:], n=20, method="inclusive")[-1],
        }
    target = _home() / (sys.argv[1] if len(sys.argv) > 1 else "cpu_tests.json")
    target.write_text(
        json.dumps(
            {"table": TABLE, "summary": summary, "rows": rows},
            ensure_ascii=False,
            indent=2,
        )
    )
    print(summary, flush=True)
    if summary["passed"] != len(rows):
        sys.exit(1)


if __name__ == "__main__":
    main()
