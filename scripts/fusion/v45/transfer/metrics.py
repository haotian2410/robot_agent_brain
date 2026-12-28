"""Diagnostics after admission. Never import these labels in the planning code."""

from collections import Counter

from shared45 import MODES, R, quant, read, rows, save
from stanza_slots import _ARM, _entities, _norm

from transfer.dev import get_tokens
from transfer.paths import OUT
from transfer.postmortem import why
from transfer.replay import CATEGORIES, observation

NAMES = {"sim_truth": "纯仿真", "sim_vision": "仿真真实", "real": "真机照片"}
RUNS = {"check0": "原版", "round1": "第一轮", "round2": "第二轮"}
SCOPE = {
    "check0": "原版",
    "round1": "第一轮",
    "new_head": "第一轮更换分类头",
    "new_frame": "第一轮更换视觉表",
    "paired_only": "同时更换分类头和视觉表",
    "round2": "第二轮含绑定核验",
}
CAUSE = {
    "correct": "正确受理",
    "mismatch": "误收",
    "task": "技能分类错误",
    "margin": "五分类分差不足",
    "domain": "四分类选错领域",
    "domain_margin": "四分类分差不足",
    "guard": "动作授权未通过",
    "complex_instruction": "判断为复杂指令",
    "relation_unresolved": "放置关系缺失",
    "unresolved_mentions": "对象短语不全",
    "ambiguous_instance": "实例不唯一",
    "near_support_unconfirmed": "支撑面不唯一或未识别",
    "additional_placement_action": "抓起任务漏掉放置动作",
    "unverified_classifier_content": "量词后的物名无证据",
    "unverified_open_selector": "缺少已打开的机构证据",
    "unverified_directional_alias": "带方位的别名缺少同类对照",
}
LEVEL = {
    "task": "JEV 五分类",
    "margin": "JEV 五分类",
    "domain": "JEV 四分类",
    "domain_margin": "JEV 四分类",
    "guard": "动作授权",
    "unresolved_mentions": "对象提取",
    "ambiguous_instance": "实例绑定",
    "relation_unresolved": "位置关系",
    "complex_instruction": "复杂度判断",
}
SHORT = {
    "robot_task": "机器人",
    "scene_layout": "场景布局",
    "scene_edit": "场景编辑",
    "scene_query": "询问",
    "standard": "完整流程",
}
REL = {
    "inside": "放入",
    "on": "放上",
    "left": "左侧",
    "right": "右侧",
    "front": "前方",
    "behind": "后方",
    "near": "附近",
}
# Human explanations only. These annotations are never used in inference or training.
AUDIT = {
    "E002": "“那瓶调料”和对象表的“调料瓶”词序不同，旧词典没有“瓶”这个简称。",
    "E012": "“那瓶”省略内容，旧词典只有“瓶子、调料瓶”等全名。",
    "E015": "“那瓶调料”和“调料瓶”词序不同，短语没有匹配到源物。",
    "E032": "“那瓶”无法直接命中旧表里的“瓶子”或“调料瓶”。",
    "E056": "“另一支”省略“笔”，旧版没有补入同句的第二个对象。",
    "E074": "“the green one”省略 block，旧版没有将 one 关联到前一个名词。",
    "E023": "把“右手边”中的“右手”识别为用手要求，两只餐盘都留下了。",
    "E097": "“另一支笔”没有排除已选的源笔，目标有两个候选。",
    "E045": "通用拦截词 other 挡住了可在同一句内确定的另一支笔。",
}


def describe(q):
    k = why(q["gate"], q)
    g = q["gate"]
    if k == "correct":
        return "对象、关系和指定手臂均一致"
    if k == "mismatch":
        return "误收，差异字段为 " + ",".join(q["diff"])
    if k == "task":
        return (
            "五分类首选"
            + SHORT.get(g["raw_task"], g["raw_task"])
            + "，预期 PickAndPlace。"
        )
    if k == "margin":
        return f"五分类首选抓放，领先第二名 {g['margin']:.4f}，低于 0.12。"
    if k == "domain":
        return f"四分类首选{SHORT[g['domain']]}，未获得机器人路由。"
    if k == "domain_margin":
        return f"四分类首选机器人，领先第二名 {g['domain_margin']:.4f}，低于 0.30。"
    if k == "guard":
        from robot_agent_brain.semantics.action_language import evidence

        signs = evidence(q["text"])
        if not signs:
            return "动作授权器没有提取到肯定的机器人操作，转完整流程。"
        return "动作授权器只识别到" + ("布局" if "L" in signs else "编辑") + "线索。"
    if k == "relation_unresolved":
        return "将“左手边”或“右手边”中的手臂词移除，丢失放置方向。"
    return AUDIT.get(q["id"], CAUSE[k]) if q["mode"] == "sim_truth" else CAUSE[k]


def code(q):
    return why(q["gate"], q)


def label(q):
    return CAUSE[code(q)]


def info(d):
    if not d or d.get("status") == "fallback":
        return ""
    return " ".join(
        str(x)
        for x in (
            d.get("s", "?"),
            REL.get(d.get("r"), ""),
            d.get("d", ""),
            d.get("arm", ""),
        )
        if x != ""
    )


def plan_state(stage, q, near):
    if not q["correct"]:
        return "未受理" if not q["accepted"] else "参数误收"
    row = near.get("/".join([stage, q["mode"], q["id"]]))
    if not row:
        return "普通关系"
    if row["method"] == "geometry":
        return "几何方向通过"
    if row["valid"]:
        return "二维点通过"
    return "离参照物过远" if "not_adjacent" in row["errors"] else "目标点被占用"


def valid(s, q, near):
    return q["correct"] and near.get("/".join((s, q["mode"], q["id"])), {}).get(
        "valid", True
    )


def mainset(stage):
    return [q for q in read(OUT / stage / "eval.json") if q["category"] in CATEGORIES]


def summary():
    near = read(OUT / "near/index.json")
    cases = {c["id"]: c for c in rows("eval") if c["category"] in CATEGORIES}
    b = read(OUT / "baseline/breakdown.json")
    out = {
        "n_instructions": len(cases),
        "language": Counter(r["lang"] for r in cases.values()),
        "by_mode": {},
        "training_overlap": read(OUT / "round2/jev/samples.json")[
            "cross_split_overlap"
        ],
        "old_exit": b,
        "performance": read(OUT / "performance/summary.json"),
        "negative": {},
        "supplemental": {},
        "unseen": {},
        "changes": {},
        "frames": {},
        "near": near,
    }
    for s in SCOPE:
        group = mainset(s)
        assert len(group) == 300 and len({(i["mode"], i["id"]) for i in group}) == 300
        for m in MODES:
            part = [q for q in group if q["mode"] == m]
            ok = sum(q["correct"] for q in part)
            accepted = sum(q["accepted"] for q in part)
            st = {
                "n": len(part),
                "authorized": sum(q["status"] != "gate" for q in part),
                "authorized_transfer": sum(q["task"] == "PickAndPlace" for q in part),
                "correct": ok,
                "accepted": accepted,
                "mistakes": accepted - ok,
                "precision": ok / accepted,
                "coverage": ok / len(part),
                "paired": sum(q["paired"] for q in part),
                "failures": Counter(code(q) for q in part if not q["correct"]),
                "oracle": sum(q["oracle"]["correct"] for q in part),
                "ids_failed": [q["id"] for q in part if not q["correct"]],
                "relations": {
                    r: sum(q["category"] == r and q["correct"] for q in part)
                    for r in CATEGORIES
                },
                "lang": {
                    l: sum(q["lang"] == l and q["correct"] for q in part)
                    for l in ("zh", "en")
                },
            }
            out["by_mode"].setdefault(m, {})[s] = st
            if s not in RUNS:
                continue
            st["preview"] = sum(valid(s, q, near) for q in part)
            neg = [q for q in read(OUT / s / "negative.json") if q["mode"] == m]
            out["negative"].setdefault(m, {})[s] = {
                "n": len(neg),
                "accepted": sum(x["accepted"] for x in neg),
            }
            extra = [
                x
                for x in read(OUT / s / "eval.json")
                if x["mode"] == m and x["category"] not in CATEGORIES
            ]
            out["supplemental"].setdefault(m, {})[s] = {
                "n": len(extra),
                "correct": sum(q["correct"] for q in extra),
                "errors": [
                    q["id"] for q in extra if q["accepted"] and not q["correct"]
                ],
            }
            if s == "check0":
                a = Counter()
                for q in part:
                    if q["error"] != "unresolved_mentions":
                        continue
                    text = _ARM.sub(lambda w: " " * len(w[0]), _norm(q["text"]))
                    n = len(
                        _entities(
                            text,
                            get_tokens(q["text"]),
                            observation(cases[q["id"]], m, False)["objects"],
                        )[0]
                    )
                    a[str(n)] += 1
                st["mention_histogram"] = a
            if s == "round2":
                base = [x for x in mainset("check0") if x["mode"] == m]
                paired = list(zip(base, part, strict=True))
                assert all(x["id"] == y["id"] for x, y in paired)
                out["changes"][m] = {
                    "new_correct": [
                        q["id"] for x, q in paired if not x["correct"] and q["correct"]
                    ],
                    "lost": [
                        q["id"] for x, q in paired if x["correct"] and not q["correct"]
                    ],
                }
                image_set = {q["sha"] for q in part}
                out["frames"][m] = {"unique_images": len(image_set)}
                if m != "sim_truth":
                    for variant, p in [
                        ("before", R / "single_task/frames"),
                        ("after", OUT / "round2/frames"),
                    ]:
                        images = [read(p / k / "observation.json") for k in image_set]
                        out["frames"][m][variant] = {
                            "batch_ms": quant([r["latency_ms"] for r in images]),
                            "objects": sum(len(r["objects"]) for r in images),
                            "unique": len(images),
                        }
        if s in RUNS:
            for source in ("truth", "vision"):
                tests = [
                    u for u in read(OUT / s / "holdout.json") if u["source"] == source
                ]
                pos = [q for q in tests if q["expected"]]
                neg = [q for q in tests if not q["expected"]]
                out["unseen"].setdefault(source, {})[s] = {
                    "positive": len(pos),
                    "negative": len(neg),
                    "correct": sum(q["correct"] for q in pos),
                    "wrong": sum(q["accepted"] and not q["correct"] for q in pos),
                    "unsafe": sum(q["accepted"] for q in neg),
                }
    assert len(cases) == 100 and not out["training_overlap"]
    assert not read(OUT / "performance/mismatches.json")
    save(OUT / "report.json", out)
    return out


if __name__ == "__main__":
    s = summary()
    for mode, experiments in s["by_mode"].items():
        print(
            mode,
            [
                (ver, q["correct"], q.get("preview"), q["mistakes"])
                for ver, q in experiments.items()
            ],
        )
