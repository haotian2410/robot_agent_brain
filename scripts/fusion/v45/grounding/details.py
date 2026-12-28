"""Display-only formatting shared between the comparison gallery and workbook."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from shared45 import read
from transfer.metrics import CAUSE

from grounding.registration import register_frame
from grounding.replay import extended, frame_for
from grounding.results import (
    BRANCHES,
    FLAT,
    NAMES,
    ROOT,
    SETS,
    STAGES,
    cases,
    key,
    latency,
    reason,
    subset,
    trigger,
    valid_keys,
)

WHY = CAUSE | {
    "ok": "正确受理",
    "task_label": "JEV 未判为抓放",
    "domain_label": "JEV 领域未判为操作",
    "margin": "JEV 分差未过门槛",
    "not_authorized": "动作冲突",
    "router_motion_conflict": "旧动作授权拦截",
    "domain_conflict_E": "保留编辑冲突拦截",
    "domain_conflict_L": "保留布局冲突拦截",
    "indirect_or_query": "间接表达或疑问",
    "unverified_transfer": "旧动作证据不足",
    "no_local_match": "局部未确认同类",
    "unverified_crop": "裁剪或方位证据不足",
    "unverified_directional_alias": "带方位的别名未确认",
    "unverified_classifier_content": "量词后物名未确认",
    "roi_scope_too_wide": "候选过多，未调用局部模型",
    "open_required": "需要先打开机构",
    "missing_frame": "全局观测不可用",
    "no_observation": "全局观测不可用",
    "conflicting_local_label": "局部返回物名冲突",
    "uncertain_local_competitor": "局部另有不确定候选",
    "conflicting_spatial_roles": "方向组合被拦截",
    "visual_placement_unconfirmed": "未取得通过核验的点位",
    "refresh_new_entity": "新物体还没有稳定身份",
    "single_task_not_applicable": "单任务无法表达",
    "non_single_quantity": "未确认是单件",
    "missing_instance": "筛选后实例为空",
    "missing_independent_action": "缺少独立动作",
    "full_planning_required": "回到完整规划",
    "unresolved_peer": "同类指代未确定",
    "missing_inventory": "没有可用对象表",
}
REL = {
    "on": "表面",
    "inside": "内部",
    "left": "左",
    "right": "右",
    "near": "旁边",
    "front": "前",
    "behind": "后",
    "shelf": "多层支撑",
    "compartment": "分格",
    "edge": "边角",
    "region": "区域",
    "absent_item": "物体缺失",
}
FIELDS = {
    "s": "源物或机构",
    "d": "目标",
    "r": "关系",
    "m": "放置模式",
    "task": "技能",
    "arm": "手臂",
    "layer": "层号",
    "extra_layer": "多余层号",
    "open_state": "开合状态",
    "absent_object": "物体缺失",
    "unsafe": "不应受理",
}
SHOW = {
    "id",
    "label",
    "kind",
    "bbox_2d",
    "aliases",
    "entity_id",
    "color",
    "support",
    "open_state",
}


def explain(x):
    if x.startswith("mismatch:"):
        return "误收 · " + "、".join(
            FIELDS.get(k, k) for k in x.partition(":")[2].split(",")
        )
    return WHY.get(x, x)


def verdict(r):
    if r.get("accepted"):
        return "正确" if r.get("correct") else "误收"
    if r.get("reason") == "no_observation" or r.get("status") == "missing":
        return "缺图或观测失败"
    return "退回"


def info(args):
    if not args or args.get("status") == "fallback":
        return "—"
    chunks = []
    for field in ("s", "r", "d", "arm", "layer"):
        if field not in args:
            continue
        value = args[field]
        chunks.append(
            {"s": "#", "d": "#", "r": "", "arm": "", "layer": "层 "}[field]
            + str(REL.get(value, value if value is not None else "?"))
        )
    if args.get("m") == "visual":
        chunks.append("视觉")
    return " ".join(chunks) or "—"


def quick(r):
    p = reason(r)
    if r["category"] == "absent_item":
        return (
            "误收"
            if r["accepted"]
            else ("无有效图" if r["status"] == "missing" else "拦截")
        )
    return explain(p)


def bind_status(r):
    f, _, _ = latency(r)
    if not f:
        return "未跑此项"
    if r["category"] == "absent_item":
        return "误收" if f["accepted"] else ("无有效图" if f["ms"] is None else "拦截")
    return verdict(f)


def rows_for_display():
    for name, m in valid_keys(FLAT):
        batch = [subset(st, name, m) for st in STAGES]
        for run in zip(*batch, strict=True):
            assert len({key(r) for r in run}) == 1
            yield name, m, run
    for m in ("sim_vision", "real"):
        a, b = (
            [r for r in read(ROOT / "replay" / st / "absence.json") if r["mode"] == m]
            for st in BRANCHES
        )
        for x, y in zip(a, b, strict=True):
            assert key(x) == key(y)
            yield "absence", m, (x, y)


def sample_name(name):
    return SETS.get(name, "缺物反例")


def candidate(r):
    g = r["gate"]
    return {
        k: g[k]
        for k in (
            "raw_task",
            "domain",
            "margin",
            "domain_margin",
            "pooled",
            "guard",
            "authorized",
        )
        if k in g
    }


def context_for(r):
    sp, m, k = key(r)
    c = cases(sp)[k]
    ev = c["modes"][m]
    src = Path(ev["image"]).resolve()
    return c, ev, src


@cache
def snapshot(sp, m, k):
    return frame_for(cases(sp)[k], m, sp)


def view_for(r):
    obs = snapshot(*key(r))
    if not obs:
        return []
    if r["mode"] != "sim_truth" and r["stage"] == "final":
        obs = register_frame(obs)
        assert obs["adjusted_boxes"] == r["adjusted_boxes"]
    return [
        {k: v for k, v in o.items() if k in SHOW}
        for o in extended(obs, r.get("additions", []))["objects"]
    ]


def source_name(name, m, ev):
    if m == "real" and ev.get("photo"):
        return {"B": "BridgeData", "R": "RT-1", "D": "DROID", "Z": "Zerith"}[
            ev["photo"][0]
        ]
    return NAMES[m] if name == "old" or m == "real" else "仿真"


def point_for(f):
    if f and f.get("point_ms") is not None:
        return read(Path(f["proof"]) / "point/manifest.json").get("point")
    return None


def roi_detail(r):
    local = trigger(r)
    if local.get("inference_ms") is None:
        return local
    d = read(ROOT / "proof/local" / local["key"] / "verified.json")
    return {
        "noun": d["term"],
        "ms": round(d["model_ms"], 1),
        "matches": d["result"]["matches"],
        "unsure": d["result"]["unsure"],
        "confirmed_ids": r["trace"].get("local_ids", []),
        "key": local["key"],
    }
