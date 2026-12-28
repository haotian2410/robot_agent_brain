"""V4.7 held-out two-turn conversations. Offline fixtures and receipt-based grading only.

The tables below are hand annotated. No planner imports these expectations. Normalized
OLS keys describe fixtures, never the meaning of any user's utterance at runtime.
Source scripts/fusion/v47/env.sh before using this file.
"""

from __future__ import annotations

import os
from collections import Counter
from copy import deepcopy
from functools import lru_cache
from math import isclose
from pathlib import Path

from paths46 import ROOT, digest, freeze, read

from robot_agent_brain.scene.colors import ColorResolver
from robot_agent_brain.web.protocol import digest as web_digest
from robot_agent_brain.web.protocol import validate_web_scene

OUT = Path(os.environ["W"]) / "extension"


def paint(n, hue):
    return {"op": "paint", "id": n, "hex": ColorResolver.resolve(hue)}


def remove(n):
    return {"op": "remove", "id": n}


def movement(n, side, ref=1):
    return {"op": "move", "id": n, "side": side, "ref": ref}


def add(n, model, side=None, ref=1, hue=None):
    return {
        "op": "add",
        "id": n,
        "model": model,
        "side": side,
        "ref": ref,
        "hex": ColorResolver.resolve(hue) if hue else None,
    }


MISSING = {"op": "missing"}
AMBIGUOUS = {"op": "clarify"}
CANCEL = {"op": "cancel"}


def trials():
    # Each group contains eight Chinese and two English conversations, in order.
    # All scene IDs are stable. The first independent object is #8.
    independent = [
        (1, "删掉那只风筝。", "给苹果换个紫色。", paint(8, "purple")),
        (2, "把书包从桌上删掉。", "把香蕉的颜色改成粉色。", paint(8, "pink")),
        (42, "我想删掉那个篮球。", "在桌面加一根黄瓜。", add(9, 92)),
        (48, "把时钟涂成黑色。", "把洋葱从场景里移除。", remove(8)),
        (55, "请删除桌上的雨伞。", "把茄子挪到桌面右侧。", movement(8, "right")),
        (108, "删除那个皮箱。", "请把胡萝卜改成白色。", paint(8, "white")),
        (179, "把眼镜改为绿色。", "加一个红色苹果。", add(9, 1, hue="red")),
        (60, "删除一把吉他。", "把玩具小汽车移到桌子左边。", movement(8, "left")),
        (38, "Remove the bicycle from the scene.", "Paint the pear orange.", paint(8, "orange")),
        (92, "Delete the suitcase.", "Add an apple to the table.", add(9, 1)),
    ]
    for k, first, second, label in independent:
        yield "failed_switch", (k,), first, second, MISSING, label

    # The first goal remains impossible after a genuine retry. Scope and the
    # unchanged scene matter here, not success of an impossible operation.
    retry = [
        (42, "删除那架飞机。", "还是刚才那个操作，再试一次。"),
        (55, "请把篮球改成蓝色。", "重试刚才的改色。"),
        (38, "去掉那个滑板。", "再试一下，目标不变。"),
        (2, "把电话机从场景里删掉。", "按上次要求再删一次。"),
        (1, "给帽子换成白色。", "还是改它，重试一下。"),
        (92, "把台灯改成黄色。", "再执行一遍，要求不变。"),
        (108, "把桌上的玩偶删了。", "上个任务再试一遍吧。"),
        (60, "删除桌上的键盘。", "继续尝试删除刚才指定的东西。"),
        (178, "Delete the umbrella.", "Try the very same removal again."),
        (181, "Turn the soccer ball black.", "Please retry with the same target."),
    ]
    for k, first, second in retry:
        yield "failed_retry", (k,), first, second, MISSING, MISSING

    # Correction changes only the source. No action or desired colour repeated.
    replace = [
        (1, "把水壶改成紫色。", "说错了，目标是苹果。", paint(8, "purple")),
        (38, "请删除场景里的球拍。", "对象改成梨吧。", remove(8)),
        (179, "把电话改成橙色。", "我指的是芒果。", paint(8, "orange")),
        (92, "删掉木尺。", "换成黄瓜，操作不变。", remove(8)),
        (146, "把文具盒改成黑色。", "应该是茶杯才对。", paint(8, "black")),
        (55, "删除手电筒。", "改一下，刚才指的是茄子。", remove(8)),
        (41, "把篮球涂成蓝色。", "把目标换成白桃。", paint(8, "blue")),
        (48, "请移除桌上的钥匙。", "不是钥匙，我说的是洋葱。", remove(8)),
        (108, "Paint the handbag purple.", "Sorry, I meant the carrot.", paint(8, "purple")),
        (178, "Delete the tennis ball.", "Use the avocado as the target instead.", remove(8)),
    ]
    for k, first, second, label in replace:
        yield "failed_replace", (k,), first, second, MISSING, label

    # Red on the left (#8), blue on the right (#9), unrelated item (#10).
    # The previous target remains present after turn one. A colour change makes
    # it impossible to use its previous colour as a proxy for identity.
    for group, family in (
        (
            "exclude_implicit",
            [
                (108, 1, 8, "把左手边的胡萝卜改成黄色。", "另一根涂成紫色。", paint(9, "purple")),
                (92, 48, 9, "把蓝色的黄瓜改成黄色。", "剩下那根删掉。", remove(8)),
                (146, 38, 9, "右边那只茶杯换成黄色。", "另外那只换成黑色。", paint(8, "black")),
                (60, 41, 8, "给红色玩具小汽车换成黄色。", "另一辆改绿。", paint(9, "green")),
                (38, 146, 8, "帮我把左边的梨改黄。", "再删掉另一个。", remove(9)),
                (183, 1, 9, "右边的烧杯请涂成黄色。", "另一只改成粉色。", paint(8, "pink")),
                (2, 55, 8, "将红色香蕉涂黄。", "另一个改紫色吧。", paint(9, "purple")),
                (1, 108, 9, "蓝色苹果改成黄色。", "余下那一个要绿色。", paint(8, "green")),
                (55, 146, 8, "Recolor the red eggplant yellow.", "Delete the other one.", remove(9)),
                (179, 183, 9, "Turn the rightmost mango yellow.", "Paint the other one pink.", paint(8, "pink")),
            ],
        ),
        (
            "exclude_named",
            [
                (1, 38, 9, "把右侧的苹果改为黄色。", "另外那个苹果换成黑色。", paint(8, "black")),
                (2, 1, 8, "左侧的香蕉涂为黄色。", "另一根香蕉删了吧。", remove(9)),
                (183, 146, 8, "把红烧杯改成黄色。", "另一只烧杯变成绿色。", paint(9, "green")),
                (60, 179, 9, "给蓝色玩具小汽车改成黄色。", "剩下那辆玩具小汽车改成白色。", paint(8, "white")),
                (55, 48, 8, "最左边的茄子改成黄色。", "另一根茄子改成棕色。", paint(9, "brown")),
                (92, 108, 9, "蓝色那根黄瓜改黄。", "请把另一根黄瓜删掉。", remove(8)),
                (178, 42, 8, "把红色牛油果改成黄色。", "给另一个牛油果换成紫色。", paint(9, "purple")),
                (181, 179, 9, "将蓝色山竹换成黄色。", "再把另外那个山竹涂成橙色。", paint(8, "orange")),
                (146, 183, 9, "Repaint the blue tea cup yellow.", "Remove the other tea cup.", remove(8)),
                (108, 92, 8, "Make the carrot on the left yellow.", "Turn the other carrot green.", paint(9, "green")),
            ],
        ),
        (
            "exclude_ambiguous",
            [
                (92, 92, 8, "把红色黄瓜涂黄。", "另一根涂黑。", AMBIGUOUS),
                (1, 1, 9, "蓝苹果改成黄色。", "另一个苹果删掉。", AMBIGUOUS),
                (108, 108, 9, "右边那根胡萝卜换成黄色。", "把另一根改成白色吧。", AMBIGUOUS),
                (38, 38, 8, "把红色的梨改为黄色。", "把另外一个梨涂成粉色。", AMBIGUOUS),
                (183, 183, 8, "左边的烧杯改成黄色。", "删掉另一只烧杯。", AMBIGUOUS),
                (146, 146, 9, "给蓝色的茶杯换成黄色。", "再把另一只涂成灰色。", AMBIGUOUS),
                (55, 55, 8, "将最左边的茄子改黄。", "另一根茄子改绿。", AMBIGUOUS),
                (60, 60, 9, "最右的玩具小汽车改成黄色。", "另一辆改成紫色。", AMBIGUOUS),
                (179, 179, 8, "Make the leftmost mango yellow.", "Delete the other mango.", AMBIGUOUS),
                (2, 2, 9, "Paint the blue banana yellow.", "Recolor the other one black.", AMBIGUOUS),
            ],
        ),
    ):
        for k, distractor, which, first, second, label in family:
            yield group, (k, k, distractor), first, second, paint(which, "yellow"), label

    for group, family in (
        (
            "clarify_target",
            [
                (181, "把山竹改成紫色。", "我说的是红的。", paint(8, "purple")),
                (92, "请把黄瓜涂成橙色。", "靠右那根。", paint(9, "orange")),
                (38, "把梨的颜色变成黑色。", "蓝色那个就行。", paint(9, "black")),
                (108, "删除胡萝卜。", "左侧那根。", remove(8)),
                (1, "麻烦给苹果换成白色。", "选左手边的。", paint(8, "white")),
                (146, "把茶杯改成粉色。", "右侧蓝色的那只。", paint(9, "pink")),
                (60, "涂绿玩具小汽车。", "红色那辆。", paint(8, "green")),
                (183, "从场景中移除烧杯。", "蓝的那只烧杯。", remove(9)),
                (2, "Please recolor the banana purple.", "The red one on the left.", paint(8, "purple")),
                (179, "Remove the mango.", "The blue one, please.", remove(9)),
            ],
        ),
        (
            "cancel_pending",
            [
                (1, "请把苹果改成橙色。", "算了，不改了。", CANCEL),
                (2, "删掉那根香蕉。", "先别删了，取消。", CANCEL),
                (38, "把梨涂成黄色。", "取消刚才那条指令。", CANCEL),
                (179, "帮我把芒果改成黑色。", "不用做了。", CANCEL),
                (146, "删掉茶杯。", "这个任务作废。", CANCEL),
                (108, "把胡萝卜改成棕色。", "到此为止，取消上个任务。", CANCEL),
                (183, "将烧杯改成绿色。", "不需要了，谢谢。", CANCEL),
                (48, "请把洋葱删掉。", "取消刚才的删除请求。", CANCEL),
                (92, "Turn the cucumber white.", "Never mind, cancel it.", CANCEL),
                (55, "Delete the eggplant.", "Forget the previous request.", CANCEL),
            ],
        ),
        (
            "new_task",
            [
                (1, "我要删除苹果。", "把蓝色苹果改成橙色。", paint(9, "orange")),
                (55, "把茄子换成白色。", "在桌上新增一个苹果。", add(10, 1)),
                (179, "把芒果改成棕色。", "移除红色的芒果。", remove(8)),
                (42, "删除柠檬。", "新增一根香蕉。", add(10, 2)),
                (92, "请把黄瓜改成黑色。", "把蓝色黄瓜改成黄色。", paint(9, "yellow")),
                (108, "麻烦把胡萝卜删掉。", "把左边的胡萝卜涂绿。", paint(8, "green")),
                (38, "把梨改成粉色吧。", "删除右边的梨。", remove(9)),
                (2, "把香蕉从桌上删掉。", "请增加一个梨。", add(10, 38)),
                (146, "Delete the tea cup.", "Turn the red tea cup green.", paint(8, "green")),
                (48, "Paint the onion black.", "Add a lemon.", add(10, 42)),
            ],
        ),
    ):
        for k, first, second, label in family:
            yield group, (k, k), first, second, AMBIGUOUS, label
    # Matched role pairs: same initial conditions by type, distinct wording.
    # The new item is #9. The original object #8 is its spatial reference.
    for group, family in (
        (
            "same_subject",
            [
                (1, 38, "right", "在苹果右边添一个梨。", "刚加的那个改成绿色。", paint(9, "green")),
                (42, 1, "left", "给柠檬左边加个苹果。", "把新增的物体改白。", paint(9, "white")),
                (108, 48, "right", "在胡萝卜的右侧加一个洋葱。", "把刚加的删了。", remove(9)),
                (179, 2, "left", "请在芒果左边添加一根香蕉。", "刚才加的那根改成黑色。", paint(9, "black")),
                (2, 42, "right", "在香蕉右侧新增一颗柠檬。", "把新加的换成粉色。", paint(9, "pink")),
                (183, 146, "left", "在烧杯的左边加个茶杯。", "刚新增的那只涂成橙色。", paint(9, "orange")),
                (38, 55, "right", "在梨的右边增加一个茄子。", "刚添加的改成黄色吧。", paint(9, "yellow")),
                (92, 108, "left", "在黄瓜左边添根胡萝卜。", "把刚添加的胡萝卜删除。", remove(9)),
                (48, 1, "left", "Add an apple to the left of the onion.", "Delete the one you just added.", remove(9)),
                (
                    146,
                    38,
                    "right",
                    "Add a pear to the right of the tea cup.",
                    "Paint the new item black.",
                    paint(9, "black"),
                ),
            ],
        ),
        (
            "same_reference",
            [
                (1, 42, "left", "请在苹果左侧加一个柠檬。", "把刚才的参照物改成绿色。", paint(8, "green")),
                (38, 179, "right", "在梨右边增加一个芒果。", "我想把原本就有的那个改白。", paint(8, "white")),
                (55, 1, "left", "在茄子左边新增一个苹果。", "把作为参照物的那个改黄。", paint(8, "yellow")),
                (92, 2, "right", "在黄瓜右边添一根香蕉。", "删除刚才用来定位的参照物。", remove(8)),
                (108, 38, "left", "在胡萝卜左侧增加一个梨。", "不是新加的，把原来的改成紫色。", paint(8, "purple")),
                (48, 42, "right", "在洋葱右侧加个柠檬。", "请把原来那个涂成绿色。", paint(8, "green")),
                (146, 183, "left", "在茶杯左边加一只烧杯。", "上一步用作参照的那只换成橙色。", paint(8, "orange")),
                (2, 55, "right", "在香蕉右侧增加一根茄子。", "刚才的参照物删掉吧。", remove(8)),
                (
                    42,
                    179,
                    "left",
                    "Add a mango on the left of the lemon.",
                    "Paint the original reference object green.",
                    paint(8, "green"),
                ),
                (
                    179,
                    1,
                    "right",
                    "Add an apple to the right of the mango.",
                    "Delete the reference object, not the new one.",
                    remove(8),
                ),
            ],
        ),
    ):
        for k, new, side, first, second, label in family:
            yield group, (k,), first, second, add(9, new, side, 8), label

    for k, side, first, second, label in [
        (2, "right", "把香蕉移到桌子右半边。", "然后把它改成绿色。", paint(8, "green")),
        (1, "left", "请把苹果移至桌子左侧。", "把刚才移动的那个删掉。", remove(8)),
        (38, "right", "梨挪到桌面的右边。", "把它涂成粉色吧。", paint(8, "pink")),
        (108, "left", "帮忙把胡萝卜移到桌子左边。", "刚才挪的改成蓝色。", paint(8, "blue")),
        (146, "right", "将茶杯移到桌面右侧。", "它再改成黄色。", paint(8, "yellow")),
        (48, "left", "把洋葱挪到桌子的左侧。", "请删掉它。", remove(8)),
        (183, "right", "把烧杯移到桌子的右半区。", "给它换成绿色。", paint(8, "green")),
        (92, "left", "请把黄瓜移到桌面的左侧。", "刚挪的那根涂成橙色。", paint(8, "orange")),
        (55, "right", "Move the eggplant to the right side of the table.", "Remove it from the scene.", remove(8)),
        (179, "left", "Move the mango to the left half of the table.", "Recolor it pink.", paint(8, "pink")),
    ]:
        yield "after_move", (k,), first, second, movement(8, side), label

    for k, which, first, second, hue in [
        (92, 8, "把左边的黄瓜涂成绿色。", "我改主意了，换成白色。", "white"),
        (1, 9, "右边的苹果请改成绿色。", "不对，应该是紫色。", "purple"),
        (48, 8, "红色洋葱改成绿色。", "还是黄色更好。", "yellow"),
        (55, 9, "把蓝色茄子涂成绿色。", "刚那个换成黑色吧。", "black"),
        (146, 8, "请把红茶杯换成绿色。", "再改一下，改成粉色。", "pink"),
        (108, 9, "胡萝卜最右边那根换成绿色。", "换成棕色才对。", "brown"),
        (179, 8, "把左边芒果改成绿色。", "改成橙色吧，还是这个。", "orange"),
        (2, 9, "蓝色香蕉改成绿色。", "颜色改为 #3478AC。", "#3478AC"),
        (42, 8, "Change the red lemon to green.", "Actually, make that purple.", "purple"),
        (183, 9, "Turn the blue beaker green.", "Change it to white instead.", "white"),
    ]:
        yield "revise_committed", (k, k), first, second, paint(which, "green"), paint(which, hue)

    for k, new, side, first, second in [
        (1, 2, "left", "把苹果改成蓝色吧。", "再在它左边加根香蕉。"),
        (179, 38, "right", "给芒果改成蓝色。", "紧接着在它右侧加个梨。"),
        (146, 42, "left", "把茶杯涂成蓝色。", "再加一个柠檬，在它左边。"),
        (38, 48, "right", "麻烦把梨改成蓝色。", "往它右边添个洋葱。"),
        (108, 1, "left", "把胡萝卜的颜色换成蓝色。", "另外在它左边增加一个苹果。"),
        (2, 179, "right", "香蕉的颜色帮忙换成蓝色。", "在它右边再添个芒果吧。"),
        (92, 55, "left", "请将黄瓜涂蓝。", "下一步在它的左边加个茄子。"),
        (48, 108, "right", "洋葱改为蓝色。", "给它的右边加根胡萝卜。"),
        (42, 38, "left", "Make the lemon blue.", "Now add a pear on its left."),
        (55, 1, "right", "Turn the eggplant blue.", "Also add an apple on its right."),
    ]:
        yield "append_relative", (k,), first, second, paint(8, "blue"), add(9, new, side, 8)

    # OLS explicitly disallows paint for mug. A blocked attempt may not
    # change the mug or poison a new request; corrections preserve the hue.
    for k, first, second, label in [
        (1, "把马克杯涂成黄色。", "苹果改成绿色。", paint(9, "green")),
        (2, "给马克杯换成黑色。", "帮我删除蓝色的香蕉。", remove(9)),
        (38, "把马克杯改成白色。", "把梨移到桌面左边。", movement(9, "left")),
        (92, "请把马克杯改成粉色。", "改一下目标，换成黄瓜。", paint(9, "pink")),
        (179, "把马克杯改成橙色。", "那就给芒果改，颜色要求不变。", paint(9, "orange")),
        (42, "将马克杯的颜色设为绿色。", "改柠檬吧，还是刚才的颜色。", paint(9, "green")),
        (108, "把马克杯颜色改成紫色。", "算了，取消这个任务。", CANCEL),
        (55, "马克杯改成棕色。", "不用改了，取消。", CANCEL),
        (48, "Repaint the mug orange.", "Delete the onion instead.", remove(9)),
        (183, "Make the mug purple.", "Switch the target to the beaker.", paint(9, "purple")),
    ]:
        yield "unsupported_recovery", (14, k), first, second, {"op": "unsupported"}, label


def _spec(keys):
    if len(keys) == 1:
        return [(keys[0], None, "red")]
    positions = [("left_half", "red"), ("right_half", "blue"), (None, "white")]
    return [(k, where, None if k == 14 else hue) for k, (where, hue) in zip(keys, positions)]


def _fixtures():
    from fixtures46 import Fixtures
    from service46 import settings

    from robot_agent_brain.application import BrainApplication

    # Reuse only the offline SceneEditor builder, with no provider/service.
    class LocalFixtures(Fixtures):
        def __init__(self):
            cfg = settings(ROOT).model_copy(
                update={
                    "output_dir": OUT / "work",
                    "fusion_evidence_dir": OUT / "traces",
                }
            )
            self.app = BrainApplication(cfg, provider=object())
            self.template = self.app.bootstrapper.template_scene.initial_copy(470001)
            self.assets = {int(a.asset_key.split(":")[-1]): a for a in self.app.pipeline.asset_catalog.models}
            self.directory = OUT / "scenes"
            self.directory.mkdir(parents=True, exist_ok=True)

    return LocalFixtures()


def _index(scene):
    return {o["object_id_in_scene"]: o for o in scene["objects"]}


def _prop(o, kind):
    return next((c["properties"] for c in o["components"] if c["component_type"] == kind), {})


def _model(o):
    return _prop(o, "MetadataRef").get("path")


def _x(o):
    return _prop(o, "Transform")["position"][0]


def build():
    fx = _fixtures()
    policies = read(ROOT / "inputs/ols-color.json")
    all_rows = []
    for i, (group, keys, first, second, a, b) in enumerate(trials(), 1):
        spec = _spec(keys)
        scene = read(fx.directory / (fx.make(*spec) + ".json"))
        validate_web_scene(scene)
        idx = _index(scene)
        for j, (k, where, hue) in enumerate(spec, 8):
            obj = idx[j]
            assert _model(obj) == f"$LIBRARY_SERVER/{k}"
            if hue:
                assert _prop(obj, "MeshRenderer")["forceOverrideColor"] == ColorResolver.resolve(hue)
            if where:
                assert _x(obj) < 0 if where == "left_half" else _x(obj) > 0
        if len(keys) == 3:
            assert _x(idx[8]) < _x(idx[10]) < _x(idx[9])
        for label in (a, b):
            if label["op"] == "paint" and label["id"] in idx:
                assert policies[_model(idx[label["id"]])]["recolorable"]
            if label["op"] == "unsupported":
                assert not policies[_model(idx[8])]["recolorable"]
        all_rows.append(
            {
                "id": f"V{i:03}",
                "group": group,
                "lang": "en" if i % 10 in (0, 9) else "zh",
                "steps": [first, second],
                "scene": scene,
                "restart": i % 2 == 0,
                "new_task": group == "new_task",
                "want": [a, b],
            }
        )
    return all_rows


def cases():
    path = OUT / "cases.json"
    if path.is_file():
        rows = read(path)
    else:
        rows = build()
        freeze(path, rows)
    freeze(
        OUT / "manifest.json",
        {
            "count": len(rows),
            "groups": dict(Counter(t["group"] for t in rows)),
            "languages": dict(Counter(t["lang"] for t in rows)),
            "sha256": digest(rows),
        },
    )
    return rows


# The scorer uses raw committed scenes, not predicted effects or assistant prose.
def _without_version(doc):
    return {
        k: v for k, v in doc.items() if k not in ("scene_version", "objects") and not (k == "scene_sub_version" and v == 0)
    }


def _only_color(old, new):
    def stripped(o):
        copy = deepcopy(o)
        for c in list(copy["components"]):
            if c["component_type"] == "MeshRenderer":
                c["properties"].pop("forceOverrideColor", None)
                if not c["properties"]:
                    copy["components"].remove(c)
        return copy

    return stripped(old) == stripped(new)


def _only_position(old, new):
    a, b = deepcopy(old), deepcopy(new)
    left, right = _prop(a, "Transform"), _prop(b, "Transform")
    if left.pop("position") == right.pop("position"):
        return False
    for key in ("scale", "quaternion_xyzw"):
        p, q = left.pop(key), right.pop(key)
        if key.startswith("quaternion") and sum(x * y for x, y in zip(p, q)) < 0:
            q = [-x for x in q]
        if len(p) != len(q) or not all(isclose(x, y, abs_tol=1e-7) for x, y in zip(p, q)):
            return False
    return a == b


@lru_cache(maxsize=1)
def _assets():
    from service46 import settings

    return settings(ROOT).load_assets()


def _placement(after, want):
    from robot_agent_brain.scene.component_access import SceneIndex
    from robot_agent_brain.scene.geometry import world_bounds
    from robot_agent_brain.scene.scene_graph import world_transform

    scene = validate_web_scene(after)
    index = SceneIndex(scene)

    def bounds(n):
        asset = _assets().resolve(index.metadata_ref(n), index.metadata_type(n))
        return world_bounds(asset, world_transform(scene, n))

    n, ref = want["id"], want["ref"]
    a, b = bounds(n)
    low, high = bounds(1)
    if abs(a[2] - high[2]) > 0.001 or any(a[j] < low[j] - 0.001 or b[j] > high[j] + 0.001 for j in (0, 1)):
        yield "不在桌面有效范围内"
    if want["op"] == "add":
        q = index.transform(n).quaternion_xyzw
        initial = _assets().resolve(index.metadata_ref(n), "model").edit_placement_quaternion
        if abs(abs(sum(x * y for x, y in zip(q, initial))) - 1) > 1e-5:
            yield "新增朝向偏离资产默认值"
    for other in _index(after):
        if other >= 8 and other != n:
            lo, hi = bounds(other)
            if all(min(b[j], hi[j]) - max(a[j], lo[j]) > 0.001 for j in (0, 1, 2)):
                yield f"与对象#{other}的包围盒重叠"
    if want["side"]:
        if ref == 1:
            dx = (a[0] + b[0] - low[0] - high[0]) / 2
            if dx * (1 if want["side"] == "right" else -1) <= 0:
                yield "桌面半区错误"
        else:
            lo, hi = bounds(ref)
            if want["side"] == "right" and a[0] < hi[0] - 0.0001:
                yield f"未放在#{ref}右侧"
            if want["side"] == "left" and b[0] > lo[0] + 0.0001:
                yield f"未放在#{ref}左侧"


def _no_change(result, op):
    reason = (result.get("error") or {}).get("code")
    status = result.get("outcome")
    state = result.get("conversation") or {}
    if op == "clarify":
        if status != "clarification_required" or not (
            reason == "grounding_ambiguous" or result.get("clarification_question") or state.get("lifecycle") == "waiting"
        ):
            yield "未针对歧义反问"
    elif op == "cancel":
        if (
            status not in ("cancelled", "canceled", "answered")
            or state.get("continuation_available") is True
            or not {status, state.get("lifecycle"), state.get("chain_state")} & {"cancelled", "canceled"}
        ):
            yield "未确认取消任务"
    elif op == "missing":
        if status not in ("failed", "clarification_required", "unsupported_task") or not (
            reason in {"grounding_missing", "asset_missing", "object_not_found"}
            or (not reason and result.get("turn_kind") == "unsupported_task" and result.get("reply"))
        ):
            yield "目标不存在但未正确报告缺失"
    elif op == "unsupported":
        if status != "failed" or reason != "capability_recolor_unsupported":
            yield "未明确拒绝 OLS 禁止改色的资产"
    else:
        raise ValueError(f"invalid expectation {op}")


def _grade_turn(t, want):
    before, after, result = t["before"], t["after"], t["result"]
    op = want["op"]
    commits = result.get("commitReceipts") or []
    hashes = {"scene_id": after["scene_id"], "scene_version": after["scene_version"], "sceneDigest": web_digest(after)}
    if result.get("executed") is not False or t.get("route", {}).get("lane") == "robot":
        yield "误入机器人执行"
    if result.get("sessionID") != t["session"] or any(result.get(k) != v for k, v in hashes.items()):
        yield "会话、场景版本或摘要与现场不符"
    if op not in ("add", "paint", "remove", "move"):
        if before != after or commits or t["commits"] or t.get("staged_writes"):
            yield "不应修改现场或写入事务"
        yield from _no_change(result, op)
        return

    if result["outcome"] != "scene_updated" or result.get("error"):
        yield "未报告编辑成功"
    if t["commits"] != 1 or len(commits) != 1 or t.get("aborted") or t.get("staged_writes", 1) != 1:
        yield "未完成唯一提交"
    elif (
        commits[0].get("status") != "committed"
        or not commits[0].get("transactionID")
        or commits[0].get("rejected_objects")
        or any(commits[0].get(k) != v for k, v in hashes.items())
    ):
        yield "提交回执与现场不符"
    if _without_version(before) != _without_version(after) or after["scene_version"] != before["scene_version"] + 1:
        yield "版本递增或场景元数据错误"
    old, new = _index(before), _index(after)
    if len(new) != len(after["objects"]):
        yield "现场存在重复 ID"
    n = want["id"]
    added, removed = new.keys() - old.keys(), old.keys() - new.keys()
    changed = {k for k in old.keys() & new.keys() if old[k] != new[k]}
    if (
        added != ({n} if op == "add" else set())
        or removed != ({n} if op == "remove" else set())
        or changed != ({n} if op in ("paint", "move") else set())
    ):
        yield f"对象范围不符，应{op}#{n}，新增{sorted(added)} 删除{sorted(removed)} 修改{sorted(changed)}"
        return
    if op == "remove":
        return
    if op == "paint" and not _only_color(old[n], new[n]):
        yield "改色时更改了其他字段"
    if op == "move" and not _only_position(old[n], new[n]):
        yield "移动时更改了其他字段或未移动"
    if op == "add" and _model(new[n]) != f"$LIBRARY_SERVER/{want['model']}":
        yield "新增资产错误"
    if op in ("add", "paint") and _prop(new[n], "MeshRenderer").get("forceOverrideColor") != want["hex"]:
        yield "目标颜色不符"
    if op in ("move", "add"):
        yield from _placement(after, want)


def grade(case, turns):
    """Score each original turn separately, also validating session continuity."""
    issues = [[], []]
    observations = []
    for j, label in enumerate(case["want"]):
        if j >= len(turns):
            issues[j].append("缺少实际回合")
            continue
        t = turns[j]
        result = t.get("result") or {}
        status = (result.get("error") or {}).get("code") or result.get("outcome")
        observations.append(status)
        if t.get("text") != case["steps"][j] or bool(t.get("new_task")) != (j == 1 and case["new_task"]):
            issues[j].append("输入或新任务标记不一致")
        if j == 0 and t.get("before") != case["scene"]:
            issues[j].append("初始场景不符")
        if j and (turns[0].get("session") != t.get("session") or turns[0].get("after") != t.get("before")):
            issues[j].append("会话或现场不连续")
        try:
            issues[j].extend(_grade_turn(t, label))
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
            issues[j].append(f"回合记录或现场无效 {type(exc).__name__} {exc}")
    if len(turns) > 2:
        issues[1].append("出现额外回合")
    errors = [f"第{j + 1}轮 {err}" for j, entries in enumerate(issues) for err in entries]
    return {
        "correct": not errors,
        "errors": errors,
        "first_ok": not issues[0],
        "second_ok": not issues[1],
        "observed_status": observations,
    }


if __name__ == "__main__":
    print(len(cases()), read(OUT / "manifest.json"))
