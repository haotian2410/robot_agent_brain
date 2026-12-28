"""Permission regressions. Reuse only the locked inputs. No actual browser or executor."""

from paths46 import ROOT, B, C, read, freeze, digest
from runtime46 import Engine, Dual
from route46 import SkipCD
from service46 import Lab, EMPTY
from ols46 import UNSUPPORTED
from bench46 import existing, store
from seal46 import check
from judge46 import objmap, asset_id, paint

OUT = ROOT / "ols_policy"


def cases():
    # The existing title can resolve to multiple variants. The capability is attached
    # to the chosen OLS model, never to the name, the displayed color or the scene ID.
    mug = read(ROOT / "development/strict-policy/0.json")["before"]
    assert asset_id(objmap(mug)[8]) == "14" and paint(objmap(mug)[8]) is None
    painted = read(ROOT / "inputs/scenes/f-2704ea1c03da1488bf.json")
    assert asset_id(objmap(painted)[9]) == "14" and paint(objmap(painted)[9]) == "#FF0000"
    return [
        (mug, "把杯子改成 #3366CC", "deny"),
        (mug, "请把桌上的马克杯改成绿色", "deny"),
        (mug, "Recolor the mug to #3366CC.", "deny"),
        (EMPTY, "加一个蓝色的马克杯", "deny"),
        (EMPTY, "新增一个橙色的螺丝刀", "deny"),
        (EMPTY, "给我增加一个绿色的糖盒", "deny"),
        (EMPTY, "Add one red mug.", "deny"),
        (mug, "在杯子的右边增加一个红色托盘", "deny"),
        (painted, "把红色的杯子改成蓝色", "deny"),
        (EMPTY, "增加一个杯子", "add14"),
        (mug, "删除杯子", "remove14"),
        (painted, "请把红色的杯子删除", "remove14"),
        (EMPTY, "加一个蓝色的苹果", "blue1"),
        (mug, "在杯子的左边增加一个蓝色的苹果", "blue1"),
    ]


def assess(rec, expected):
    before = rec["before"]
    after = rec["after"]
    old = objmap(before)
    new = objmap(after)
    err = (rec["result"].get("error") or {}).get("code")
    if expected == "deny":
        return bool(err == UNSUPPORTED and rec["commits"] == 0 and before == after)
    if rec["commits"] != 1 or err:
        return False
    if expected == "remove14":
        return old.keys() - new.keys() == ({9} if 9 in old else {8}) and all(old[i] == new[i] for i in new)
    if expected in ("add14", "blue1"):
        ref, color = ("14", None) if expected == "add14" else ("1", "#0000FF")
        return bool(
            8 + int(bool(old)) in new
            and len(new) == 8 + int(bool(old)) + 1
            and all(new[i] == old[i] for i in old)
            and asset_id(new[max(new)]) == ref
            and paint(new[max(new)]) == color
        )
    raise ValueError("unknown label")


def run():
    check()
    inputs = cases()
    freeze(
        OUT / "inputs.json",
        [
            dict(id=f"OLS{j:02}", before=scene, text=text, want=want)
            for j, (scene, text, want) in enumerate(inputs, 1)
        ],
    )
    labs = {
        v: Lab(OUT / v / "scratch", domain=B / "heads/domain.npz" if v == "A" else C / "domain-paired.npz")
        for v in "ABC"
    }
    engine = Engine(labs["C"].svc.app)
    try:
        for j, (scene, text, want) in enumerate(inputs, 1):
            for v in "CBA" if j <= 3 else "C":
                lab = labs[v]
                key = digest([v, text, scene])
                name = f"OLS{j:02}"
                dest = OUT / v / "records" / (name + ".json")
                if existing(dest, key):
                    continue
                lab.start(scene)
                hook = Dual(lab, engine) if v == "C" else SkipCD(engine.heads) if v == "B" else None
                rec = lab.turn(text, hook=hook, retry=True)
                rec.update(id=name, route=hook.trace if hook else {"lane": "full"})
                store(dest, key, rec)
                print(
                    name,
                    v,
                    text,
                    assess(rec, want),
                    rec["route"]["lane"],
                    rec["commits"],
                    rec["result"].get("reply", "")[:115],
                    flush=True,
                )
    finally:
        for lab in labs.values():
            lab.close()
        engine.close()


if __name__ == "__main__":
    run()
