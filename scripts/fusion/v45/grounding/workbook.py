"""Build the data tables for the verified V4.5 spreadsheet renderer."""

from __future__ import annotations

from shared45 import save

from grounding.details import (
    REL,
    bind_status,
    context_for,
    explain,
    info,
    point_for,
    quick,
    rows_for_display,
    sample_name,
    source_name,
    verdict,
)
from grounding.results import (
    BRANCHES,
    NAMES,
    ROOT,
    SETS,
    SHORT,
    STAGE_NAMES,
    STAGES,
    correct,
    latency,
    read,
    trigger,
    valid_keys,
)


def n(v):
    return round(v, 2) if v is not None else None


def make():
    report = read(ROOT / "report.json")
    records = report["comparisons"]
    tabs = []

    def add(name, title, note, headers, lines, widths=()):
        fields = headers.split()
        assert len(fields) == len(set(fields)) and all(
            len(x) == len(fields) for x in lines
        ), name
        tabs.append(
            {
                "name": name,
                "title": title,
                "note": note,
                "columns": fields,
                "widths": widths,
                "rows": lines,
            }
        )

    if report.get("point_review"):
        from grounding.review.tables import append

        append(add, report)
    outline = []
    changes = []
    clocks = []
    extras = []
    for k, m in valid_keys():
        data = records[f"{k}/{m}"]
        for st in BRANCHES:
            s = data[st]
            cols = [
                SETS[k],
                NAMES[m],
                STAGE_NAMES[st],
                s["n"],
                s["accepted"],
                s["correct"],
                s["errors"],
                s["success"],
                s["precision"],
            ]
            if k not in SHORT:
                extras.append(cols)
                continue
            timer = s["timing"]
            allin = timer["preview"]
            outline.append(
                cols
                + [
                    allin["correct"],
                    allin["errors"],
                    allin["success"],
                    allin["wall"]["mean"],
                    allin["wall"]["p95"],
                ]
            )
            for label, d in [
                ("全局感知每张图", timer["global"]),
                ("每帧校框", timer["registration"]),
                ("无局部缓存", timer["first"]),
                ("同帧复用", timer["same_frame"]),
                ("仅局部模型", timer["inference_ms"]),
                ("入口含选点", allin["wall"]),
                ("入口无额外模型", allin["no_extra"]),
                ("入口正确项", allin["successful"]),
                ("仅选点", allin["point_ms"]),
            ]:
                if d["n"]:
                    clocks.append(
                        [
                            SETS[k],
                            NAMES[m],
                            STAGE_NAMES[st],
                            label,
                            d["n"],
                            d["mean"],
                            d["p50"],
                            d["p95"],
                        ]
                    )
        if k in SHORT:
            changes.append(
                [
                    SETS[k],
                    NAMES[m],
                    data["n_photos"],
                    *[data["ablation"][s]["correct"] for s in STAGES],
                    len(data["gains"]),
                    len(data["lost"]),
                    len(data["preview_pair"]["gains"]),
                    len(data["preview_pair"]["lost"]),
                ]
            )
    base = "样本 模式 版本 总数 受理 参数正确 参数误收 正确受理率 受理准确率"
    add(
        "严格预览",
        "普通抓放  /  参数与独立预览",
        "正确受理率取全部指令作分母，受理准确率只算受理项。预览重新调用模型，耗时以毫秒计，从已有全局对象表开始。组合统计行请勿相加。",
        base + " 预览正确 预览误收 预览成功率 预览均值 预览P95",
        outline,
        [155, 108, 92],
    )
    add(
        "变化来源",
        "每多启用一项机制后，能正确受理多少条",
        "各阶段都沿用相同的对象表。分差合并只影响纯仿真。新增和丢失按同一指令配对统计，预览来自独立的完整入口。",
        "样本 模式 图像数 上一版 统一动作判断 双头分差 物名及修饰 局部校框 局部复核 参数新增 参数丢失 预览新增 预览丢失",
        changes,
    )
    add(
        "耗时",
        "分阶段耗时  /  毫秒",
        "各计时范围有重叠，不相加。复用只限同相机、同图、同编号版本、同框和同物名。缺少有效全局观测时没有下游耗时。",
        "样本 模式 版本 阶段 计时数 平均 P50 P95",
        clocks,
        [154, 122, 94, 206, 100, 100, 100, 100],
    )
    tab = {"old": [], "sim": [], "new": [], "extra": [], "absence": []}
    misses = []
    rois = []
    paths = []
    diffs = []
    for name, m, run in rows_for_display():
        a, b = run[0], run[-1]
        _, ev, path = context_for(b)
        pa, ca, _oa = latency(a)
        pb, cb, _ob = latency(b)
        pre = [b["id"], NAMES[m], b["text"]]
        q = [
            *pre,
            sample_name(name),
            b["lang"],
            REL.get(b["category"], b["category"]),
            info(b["expected"]),
            quick(a),
            quick(b),
            info(b.get("args")),
            info(b.get("decoded")),
            bind_status(a),
            bind_status(b),
            n(pa.get("ms")),
            n(pb.get("ms")),
            explain(pb.get("reason", "")),
            info(pb.get("args")),
            info(pb.get("decoded")),
            b["gate"]["raw_task"],
            n(b["gate"]["margin"]),
            b["gate"].get("domain"),
            n(b["gate"].get("domain_margin")),
            "是" if b["gate"].get("pooled") else "否",
            n(ca[0]["wall_ms"]) if ca else None,
            n(cb[0]["wall_ms"]) if cb else None,
            n(sum(x["wall_ms"] for x in cb[1:]) / 3) if cb else None,
            source_name(name, m, ev),
            path.name,
        ]
        k = (
            name
            if name in tab
            else ("new" if name in ("real", "blind", "external") else "extra")
        )
        tab[k].append(q)
        if (not correct(b) or (pb and not correct(pb))) and k not in (
            "extra",
            "absence",
        ):
            misses.append(
                [
                    *pre,
                    sample_name(name),
                    quick(b),
                    bind_status(b),
                    explain(pb.get("reason", "")),
                    info(b["expected"]),
                    info(b.get("decoded")),
                    info(pb.get("decoded")),
                    path.name,
                ]
            )
        if trigger(b) or pb.get("local"):
            local = trigger(b)
            fresh = pb.get("local") or {}
            rois.append(
                [
                    *pre,
                    sample_name(name),
                    local.get("term"),
                    explain(b["trace"].get("before_local", {}).get("reason", "")),
                    local.get("count"),
                    str(local.get("matches", [])),
                    str(local.get("unsure", [])),
                    n(local.get("inference_ms")),
                    quick(b),
                    str(fresh.get("matches", [])),
                    str(fresh.get("unsure", [])),
                    n(fresh.get("inference_ms")),
                    bind_status(b),
                    explain(pb.get("reason", "")),
                    local.get("key"),
                ]
            )
        if k in ("old", "sim", "new") and (
            correct(a) != correct(b) or correct(pa) != correct(pb)
        ):
            diffs.append(
                [
                    *pre,
                    sample_name(name),
                    *[quick(x) for x in run],
                    verdict(pa),
                    verdict(pb),
                    explain(pb.get("reason", "")),
                ]
            )
        paths.append(
            [
                *pre,
                sample_name(name),
                str(path),
                b.get("obs_id"),
                str(ROOT / "replay/final" / (b["split"] + ".json")),
                pa.get("proof"),
                pb.get("proof"),
                str(ROOT / "proof/local" / trigger(b)["key"]) if trigger(b) else None,
                str(point_for(pb).get("point_xy")) if point_for(pb) else None,
            ]
        )
    fields = "编号 模式 用户原句 样本 语言 类型 人工预期 上版参数 本轮参数 模型本地编号 映射到标注 上版预览 本轮预览 上版预览毫秒 本轮预览毫秒 入口回退原因 入口本地编号 入口映射编号 JEV首选 技能分差 领域首选 领域分差 合并分差 上版首判毫秒 本轮首判毫秒 同帧复用毫秒 来源 照片"
    note = "按原句核对指令。视觉编号与人工标注编号分开，问号表示框无法唯一匹配。预览是独立调用，参数与预览可能不同。"
    for code, title in (
        ("old", "原普通抓放"),
        ("sim", "新仿真"),
        ("new", "新实拍"),
        ("extra", "原其他任务"),
        ("absence", "缺物反例"),
    ):
        add(
            title,
            title + "  /  逐条核验",
            note if code != "extra" else "这些用例另算参数回归，未计入普通抓放耗时。",
            fields,
            tab[code],
            [78, 114, 340],
        )
    add(
        "变化项",
        "同一条指令在何处改变结果",
        "参数变化先看中间阶段。预览重新运行时会重新计算候选和点位。",
        "编号 模式 用户原句 样本 上版 动作判断 分差 名称 校框 局部复核 上版预览 本轮预览 入口原因",
        diffs,
        [76, 110, 330],
    )
    add(
        "未通过",
        "本轮未正确受理或预览未完成",
        "包括主动退回、观测失败、参数误收和点位失败。同图可在离线核对页按编号搜索。",
        "编号 模式 用户原句 样本 参数阶段 预览阶段 预览退回原因 人工预期 参数映射 预览映射 照片",
        misses,
        [76, 110, 330],
    )
    add(
        "局部复核",
        "请求触发原因及返回的局部序号",
        "序号只在该次裁剪拼图内有效。候选过多会提前退出。首次和独立入口各保留自己的结果，未合并投票。",
        "编号 模式 用户原句 样本 复核物名 原因 候选数 首次匹配 首次不确定 首次推理毫秒 参数判定 入口匹配 入口不确定 入口推理毫秒 预览判定 入口原因 证据键",
        rois,
        [76, 110, 318],
    )
    add(
        "原任务补充",
        "旧矩阵  /  抓起、机构与视觉选点",
        "这里仅比较任务参数。原全部任务为每模式 150 条，包含总览中的旧题。",
        base,
        extras,
    )
    bad = []
    for sp, d in report["negative"].items():
        for mode, arms in d.items():
            for st, z in arms.items():
                name = {
                    "challenge": "新增干扰",
                    "holdout": "既有留出",
                    "negative": "原干扰",
                    "absence": "照片缺物",
                }[sp]
                lab = (
                    "视觉共用头"
                    if mode == "real" and sp in ("challenge", "holdout")
                    else NAMES[mode]
                )
                bad.append(
                    [
                        name,
                        lab,
                        STAGE_NAMES[st],
                        z["tested"],
                        z["no_frame"],
                        len(z["wrong_admit"]),
                        " ".join(z["wrong_admit"]),
                        len(z["preview_wrong"]) if sp == "absence" else None,
                    ]
                )
    add(
        "反例",
        "不应简化为一次抓放的指令",
        "合成反例只比较一次视觉共用头，不按两种视觉模式重复计数。仅缺物照片另跑了预览。",
        "类型 分支 版本 反例数 无图 参数误收 误收编号 预览误收",
        bad,
        [140, 134, 100, 95, 95, 100, 425, 100],
    )
    paired = []
    for k, m in valid_keys(SHORT):
        p = report.get("paired_performance", {}).get(k + "/" + m)
        if not p:
            continue
        row = [SETS[k], NAMES[m], p["same_correct"]["round2"]["n"]]
        row.extend(n(p["same_correct"][st].get("mean")) for st in BRANCHES)
        row += [p["same_correct_no_extra"]["round2"]["n"]]
        row.extend(n(p["same_correct_no_extra"][st].get("mean")) for st in BRANCHES)
        row += [
            p["roi_count"],
            len(p["roi_gained"]),
            len(p["roi_retained"]),
            len(p["roi_wrong"]),
            len(p["roi_withheld"]),
            n(p["roi_time"].get("mean")),
        ]
        paired.append(row)
    if paired:
        add(
            "同题耗时",
            "两版均正确的同一批指令与局部复核收益",
            "同题取两次独立预览都正确的交集。无额外调用指两版均未调用局部视觉或选点。末六列只统计本轮调用局部视觉的入口。耗时均为毫秒。",
            "批次 模式 同题数 上版同题 本轮同题 无额外调用数 上版无额外 本轮无额外 局部调用 新增正确 维持正确 局部后误收 局部后回退 局部均值",
            paired,
            [156, 110, 90, 106, 106, 128, 115, 115],
        )
    if "regional_regression" in report:
        extra = read(ROOT / "audit/scope/independent.json")
        regs = []
        for r in sorted(
            extra, key=lambda x: (x["mode"], x["id"], BRANCHES.index(x["stage"]))
        ):
            val = verdict(r)
            hit = (
                "命中"
                if r["region_hit"]
                else ("落点在区外" if r["correct"] else "未正确受理")
            )
            regs.append(
                [
                    r["id"],
                    NAMES[r["mode"]],
                    r["text"],
                    "原版" if r["stage"] == "round2" else "区域修正后",
                    val,
                    info(r["args"]),
                    " ".join(map(str, r["expected_region"])),
                    " ".join(map(str, r["xy"] or [])),
                    hit,
                    n(r["ms"]),
                    explain(r["reason"]),
                    r["proof"],
                ]
            )
        add(
            "区域补测",
            "对照原版和修正后的独立选点",
            "补测独立计分。区域为归一化左上及右下坐标。只有对象、任务参数与点位均正确才算命中。原其他任务页保留冻结成绩。",
            "编号 模式 用户原句 版本 参数与预览 观测参数 期望区域 选中点 区域判断 总耗时 回退原因 证据",
            regs,
            [68, 110, 310, 135, 133, 225, 180, 130, 132, 103, 248, 360],
        )
    if "box_coverage" in report:
        inspections = []
        for k, title in [
            ("B", "BridgeData"),
            ("R", "RT-1"),
            ("D", "DROID"),
            ("Z", "Zerith"),
            ("all_real", "新图合计"),
            ("held", "其中独立留出"),
            ("old", "原实拍"),
        ]:
            source = report["box_coverage"][k]
            for st in BRANCHES:
                z = source[st]
                inspections.append(
                    [
                        title,
                        STAGE_NAMES[st],
                        source["photos"],
                        source["n"],
                        z["possible"],
                        z["correct"],
                        z["errors"],
                        z["wrong_without_boxes"],
                        z["calls"],
                        n(z["wall"]["mean"]),
                        z["success"],
                        z["precision"],
                    ]
                )
        add(
            "实拍来源",
            "先看全局对象表能否覆盖任务，再看独立预览",
            "双框覆盖只按位置匹配源物和参照物，不要求物名正确。误收含未通过原定位阈值的预览。来源分组与合计行请勿相加。",
            "来源 版本 图片数 指令数 双框覆盖 正确预览 误收 缺框仍误收 局部调用 入口均值 成功率 受理准确率",
            inspections,
            [160, 106, 94, 94, 104, 104, 92, 124, 101, 108, 105, 124],
        )
    if "updated_parameter_totals" in report:
        after = []
        for m, totals in report["updated_parameter_totals"].items():
            z = report["regional_regression"]["by_mode"][m]
            after.append(
                [
                    NAMES[m],
                    totals["round2"]["correct"],
                    totals["first"]["correct"],
                    totals["postcheck"]["correct"],
                    totals["postcheck"]["errors"],
                    z["round2"]["region_hits"],
                    z["final"]["region_hits"],
                    n(z["round2"]["wall"]["mean"]),
                    n(z["final"]["wall"]["mean"]),
                ]
            )
        add(
            "修正后对照",
            "补测对原 150 条任务的影响",
            "四个参数列按每种模式 150 条统计。区域命中和耗时只统计 20 条特殊放置，按独立预览判定。原始冻结成绩未覆盖。",
            "模式 上版参数正确 冻结参数正确 修正参数正确 修正参数误收 上版区域命中 修正区域命中 上版区域毫秒 修正区域毫秒",
            after,
            [135, 144, 144, 144, 144, 144, 144, 149, 149],
        )
    add(
        "证据位置",
        "按照片和任务编号查证据",
        "文件均在本机。局部证据目录含原始请求摘要、模型结果和裁剪索引，预览目录含原始解析与结果。",
        "编号 模式 用户原句 样本 图片路径 观测编号 参数记录 上版预览 本轮预览 首次复核 预览点位",
        paths,
        [74, 111, 300, 130, 370],
    )
    save(ROOT / "workbook.json", {"sheets": tabs})
    print([(s["name"], len(s["rows"])) for s in tabs])


if __name__ == "__main__":
    make()
