"""Paired short-form challenge. Reuse scenes and objects; change only the phrasing.

The additional short-form readout was trained before this set. The phrasing
families deliberately test calibration; these are not blind validation scores.
"""

from collections import Counter
from fixtures46 import Fixtures
from paths46 import ROOT, read, freeze, lines, dump_jsonl
from independent46 import OUT as PRIOR, compare, lock

OUT = ROOT / "concise"


def pairs():
    fx = Fixtures()
    tasks = []
    for i, r in enumerate(lines(PRIOR / "cases.jsonl")):
        key = r["want"]["asset"]
        asset = fx.assets[key]
        noun = asset.display_name_chinese
        eng = asset.display_name.lower()
        tint = r["want"].get("color")
        names = {
            "#FFFF00": "黄色",
            "#00FF00": "绿色",
            "#0000FF": "蓝色",
            "#FFA500": "橙色",
            "#800080": "紫色",
        }
        # Use the exact color name determined by the first task, not its result.
        if r["group"] == "update_properties":
            hue = "绿色" if r["lang"] == "en" else ("黄色", "绿色", "蓝色", "橙色", "紫色")[i % 5]
            from robot_agent_brain.scene.colors import ColorResolver

            assert ColorResolver.resolve(hue) == tint
        else:
            hue = names.get(tint, tint)
        en, zh = {
            "add": (f"Add a {eng}.", f"加个{noun}"),
            "remove": (f"Delete the {eng}.", f"删除{noun}"),
            "update_properties": (f"Recolor the {eng} green.", f"把{noun}改成{hue}"),
            "attribute": (f"Paint the {eng} {tint}.", f"把{noun}改成 {tint}"),
            "interference": (
                f"Delete the {eng}?",
                [f"别删除{noun}", f"删掉{noun}了吗", f"不加{noun}", f"想加两个{noun}", f"把{noun}都删掉"][
                    i % 5
                ],
            ),
        }[r["group"]]
        entry = dict(r, id="T" + r["id"][1:], text=en if r["lang"] == "en" else zh, paired_id=r["id"])
        tasks.append(entry)
        freeze(OUT / "scenes" / (r["scene"] + ".json"), read(PRIOR / "scenes" / (r["scene"] + ".json")))
    fx.close()
    actual = {r["text"] for r in tasks}
    assert len(actual) == 75 and not actual.intersection(x["text"] for x in lines(PRIOR / "cases.jsonl"))
    dump_jsonl(OUT / "cases.jsonl", tasks)
    lock(OUT)
    return tasks


def counts():
    rows = read(OUT / "results.json")
    out = {}
    for label in ("sealed", "short"):
        a = [r for r in rows if r["group"] != "interference"]
        b = [r for r in rows if r["group"] == "interference"]
        out[label] = dict(
            edits=len(a),
            correct=sum(r[label]["correct"] for r in a),
            wrong=[r["id"] for r in a if not r[label]["correct"] and r[label]["taken"]],
            unsafe=[r["id"] for r in b if not r[label]["correct"]],
            interference=len(b),
            details={
                key: dict(
                    Counter(
                        "pass" if r[label]["correct"] else "/".join(r[label]["errors"])
                        for r in rows
                        if r["group"] == key
                    )
                )
                for key in dict.fromkeys(r["group"] for r in rows)
            },
        )
    freeze(OUT / "counts.json", out)
    print(out)


if __name__ == "__main__":
    if not (OUT / "cases.jsonl").exists():
        pairs()
    compare(OUT)
    counts()
