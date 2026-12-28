"""Feed the existing Brain experiment workbook renderer from audited JSON artifacts."""

from shared45 import rows, save

from transfer.metrics import (
    LEVEL,
    MODES,
    NAMES,
    REL,
    RUNS,
    SCOPE,
    SHORT,
    code,
    describe,
    info,
    label,
    mainset,
    plan_state,
    summary,
)
from transfer.paths import OUT


def book():
    S = summary()
    tables = []

    def add(name, title, note, fields, widths, lines):
        assert len(widths) == len(fields)
        tables.append(
            {
                "name": name,
                "title": title,
                "note": note,
                "columns": fields,
                "widths": widths,
                "rows": lines,
            }
        )

    ix = {s: {(q["mode"], q["id"]): q for q in mainset(s)} for s in RUNS}
    tab = []
    for m in MODES:
        for s, title in RUNS.items():
            stats = S["by_mode"][m][s]
            tab.append(
                [
                    NAMES[m],
                    ("新 JEV" if s == "round2" else "原 JEV"),
                    title + " Stanza",
                    100,
                    100,
                    stats["accepted"],
                    stats["correct"],
                    stats["mistakes"],
                ]
            )
    add(
        "总览",
        "普通抓放的受理率与参数正确率",
        "同题复测，每种模式 100 条。有效命中率为正确受理数除以 100。需要视觉选点的任务另见“相邻放置”。",
        [
            "运行模式",
            "分类器",
            "填参器",
            "题数",
            "可评",
            "受理",
            "正确",
            "误收",
            "受理正确率",
            "有效命中率",
        ],
        [122, 115, 155, 79, 79, 79, 79, 80, 132, 132],
        tab,
    )
    misses = []
    for k, q in ix["check0"].items():
        if q["mode"] != "sim_truth" or q["accepted"]:
            continue
        g = q["gate"]
        oracle = (
            "答对"
            if q["oracle"]["correct"]
            else "源与目标对调"
            if q["oracle"]["accepted"]
            else "仍回退"
        )
        misses.append(
            [
                q["id"],
                q["text"],
                LEVEL[code(q)],
                describe(q),
                label(ix["round1"][k]),
                label(ix["round2"][k]),
                oracle,
                SHORT.get(g["raw_task"], g["raw_task"]),
                g["margin"],
                SHORT[g["domain"]],
                g["domain_margin"],
            ]
        )
    assert len(misses) == 41
    add(
        "原版未受理41条",
        "纯仿真未进入快速预览的 41 条指令",
        "每条只记首次退出原因。最后的两项分差均为最高分减次高分。指定技能复查只用于定位原因。",
        [
            "编号",
            "用户原句",
            "首次退出阶段",
            "原因",
            "第一轮",
            "第二轮",
            "指定技能复查",
            "技能首选",
            "五分类分差",
            "领域首选",
            "四分类分差",
        ],
        [82, 345, 135, 370, 152, 154, 142, 143, 120, 115, 120],
        misses,
    )
    extra = []
    for m in MODES:
        for s, name in SCOPE.items():
            z = S["by_mode"][m][s]
            extra.append(
                [
                    NAMES[m],
                    name,
                    z["authorized"],
                    z["authorized_transfer"],
                    z["accepted"],
                    z["correct"],
                    z["mistakes"],
                    z.get("preview"),
                    z["oracle"],
                    z["paired"] if m != "sim_truth" else None,
                ]
            )
    add(
        "单项改动",
        "在同一批指令上分别替换分类头和视觉表",
        "“分类后进入”包含错分为抓起等技能的指令。指定技能只作诊断。两框匹配按原评测框关联，与类别名称无关。空白表示不适用或未跑后续选点。",
        [
            "模式",
            "方案",
            "分类后进入",
            "选中抓放",
            "受理",
            "参数正确",
            "误收",
            "预览可用",
            "指定技能正确",
            "两框匹配",
        ],
        [115, 238, 130, 119, 92, 110, 91, 109, 140, 115],
        extra,
    )
    allcases = []
    for m in MODES:
        for key, q in ix["round2"].items():
            if q["mode"] != m:
                continue
            z = ix["check0"][key]
            one = ix["round1"][key]
            allcases.append(
                [
                    q["id"],
                    NAMES[m],
                    q["text"],
                    REL[q["category"]],
                    label(z),
                    label(one),
                    label(q),
                    plan_state("round2", q, S["near"]),
                    info(q["expected"]),
                    info(q.get("args")),
                    info(q.get("decoded")),
                    q["sha"][:12],
                ]
            )
    add(
        "三模式逐句",
        "100 条普通抓放在三种模式下的逐句结果",
        "参数从左至右为源编号、关系、参照编号和手臂。观测编号只在当帧有效，映射列使用原标注编号。预期未列手臂表示未指定。",
        [
            "编号",
            "模式",
            "用户原句",
            "目标关系",
            "原版",
            "第一轮",
            "第二轮",
            "第二轮预览",
            "预期参数",
            "观测参数",
            "映射到标注后",
            "画面指纹",
        ],
        [85, 120, 328, 103, 167, 175, 168, 146, 162, 171, 171, 140],
        allcases,
    )
    snaps = []
    for m in MODES:
        for c in rows("eval"):
            k = (m, c["id"])
            if k not in ix["round2"] or c["category"] != "near":
                continue
            r = ix["round2"][k]
            spot = S["near"].get("round2/" + m + "/" + c["id"], {})
            result = plan_state("round2", r, S["near"])
            kind = {"geometry": "几何选方向", "vlm": "VLM 选点"}.get(
                spot.get("method"), "未进入"
            )
            point = spot.get("point") or {}
            coords = point.get("point_xy", [None, None])
            snaps.append(
                [
                    r["id"],
                    NAMES[m],
                    r["text"],
                    label(r),
                    kind,
                    result,
                    REL.get(spot.get("geometry", {}).get("relation")),
                    coords[0],
                    coords[1],
                    len(spot["ms"]) if spot.get("ms") else 0,
                ]
            )
    add(
        "相邻放置",
        "用户只说“旁边”时如何落到可用预览",
        "二维点以图像左上角为原点，横纵坐标都归一化到 0 至 1000。没有下发控制请求。",
        [
            "编号",
            "模式",
            "用户原句",
            "参数结果",
            "处理方式",
            "预览结果",
            "空闲方向",
            "水平坐标",
            "垂直坐标",
            "选点调用数",
        ],
        [85, 112, 302, 179, 126, 158, 110, 100, 100, 120],
        snaps,
    )
    cat = []
    for m in MODES:
        for rel, v in REL.items():
            part = [
                k
                for k, q in ix["round2"].items()
                if q["category"] == rel and q["mode"] == m
            ]
            cat.append(
                [NAMES[m], v, len(part)]
                + [sum(ix[s][key]["correct"] for key in part) for s in RUNS]
                + [
                    sum(ix["round2"][key]["accepted"] for key in part),
                    sum(
                        ix["round2"][key]["accepted"]
                        and not ix["round2"][key]["correct"]
                        for key in part
                    ),
                ]
            )
    add(
        "按关系汇总",
        "按放置关系统计正确受理条数",
        "每种模式含放入 20 条、放上 20 条、四个明确方向各 12 条和附近 12 条。",
        [
            "模式",
            "放置关系",
            "题数",
            "原版正确",
            "第一轮正确",
            "第二轮正确",
            "第二轮受理",
            "第二轮误收",
        ],
        [120, 120, 100, 120, 120, 120, 122, 122],
        cat,
    )
    per = []
    for m in MODES:
        for s, v in RUNS.items():
            a = S["performance"][s][m]
            per.append(
                [
                    NAMES[m],
                    v,
                    a["matched"],
                    a["total_ms"]["n"],
                    a["total_ms"]["mean"],
                    a["total_ms"]["p50"],
                    a["total_ms"]["p95"],
                    a["embedding_ms"]["p50"],
                    a["head_ms"]["p50"],
                    a["parse_ms"]["p50"],
                    a["compile_ms"]["p50"],
                ]
            )
    add(
        "实测耗时",
        "对象表就绪后的规划耗时（毫秒）",
        "实际调用 JEV 与中英文 Stanza。两者并行，分项耗时不相加。首帧识别、选点和回退至完整模型的耗时不在此表中。",
        [
            "模式",
            "版本",
            "与复算一致",
            "调用数",
            "平均",
            "中位数",
            "P95",
            "向量中位数",
            "分类中位数",
            "句法中位数",
            "编译中位数",
        ],
        [117, 100, 127, 94, 87, 92, 90, 130, 130, 126, 129],
        per,
    )
    aux = []
    for s, name in RUNS.items():
        for m in MODES:
            t = S["supplemental"][m][s]
            aux.append(
                [
                    NAMES[m],
                    name,
                    30,
                    S["negative"][m][s]["accepted"],
                    t["n"],
                    t["correct"],
                    len(t["errors"]),
                    "、".join(t["errors"]),
                ]
            )
    add(
        "其他任务回归",
        "普通抓放以外的误收检查",
        "干扰题为 30 条非单任务。其他任务含 20 条特殊放置和 30 条抓起或开关。两组都未计入普通抓放结果。",
        [
            "模式",
            "版本",
            "干扰题数",
            "干扰误收",
            "其他题数",
            "其他正确",
            "其他误收",
            "其他误收编号",
        ],
        [120, 100, 114, 115, 114, 114, 115, 326],
        aux,
    )
    save(OUT / "workbook.json", {"sheets": tables})


if __name__ == "__main__":
    book()
