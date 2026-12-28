"""Tabs in the existing workbook. No image labels enter these summaries."""

from shared45 import read

from grounding.results import NAMES
from grounding.review.bench import params
from grounding.review.report import GROUPS, KINDS, OUT, files, group, kind, source

STATUS = {"observed": "有编号", "estimated": "仅估计点", "unresolved": "仅语义"}


def label(v):
    sem = v["target_semantics"]
    return " · ".join(
        [
            str(x)
            for x in (
                sem["name"],
                sem.get("color"),
                sem.get("selection"),
                f"第{sem['layer']}层" if sem.get("layer") else None,
                sem.get("open_state"),
            )
            if x
        ]
    )


def pos(tip):
    if tip:
        return ", ".join(map(str, tip["point_xy"]))
    return None


def role(part):
    if not part:
        return [None] * 4
    return [
        label(part),
        STATUS[part["binding_status"]],
        part["target"],
        pos(part["target_2d"]),
    ]


def append(add, report):
    review = report["point_review"]
    totals = []
    for key, summary in review["direct"].items():
        name, m = key.split("/")
        previous = (
            report["comparisons"]
            .get(key, {})
            .get("final", {})
            .get("timing", {})
            .get("preview", {})
        )
        totals.append(
            [
                GROUPS[name],
                NAMES[m],
                summary["n"],
                previous.get("accepted"),
                summary["delivered"],
                summary["rate"],
                summary["with_ids"],
                summary["with_hint_no_unresolved"],
                summary["with_unresolved"],
                summary["n"] - summary["delivered"],
                previous.get("wall", {}).get("mean"),
                summary["time_ms"]["mean"],
                summary["time_ms"]["p95"],
            ]
        )
    add(
        "审核交接",
        "视觉任务交接   /   物体未定位时保留语义",
        "仅统计是否生成审核文件。编号齐全、含估计点、含纯语义三列互斥。毫秒数从已有观测表开始。控制端未执行。",
        "样本 模式 输入数 原预览数 交接数 交接率 编号齐全 含估计点 含纯语义 退回 原均时ms 新均时ms 新P95ms",
        totals,
        [122, 112, 72, 89, 82, 87, 93, 93, 93, 75, 100, 100, 100],
    )
    summary, paired = [], []
    direct = files(OUT / "direct")
    tests = files(OUT / "estimate")
    for key, r in sorted(
        direct.items(),
        key=lambda x: (list(GROUPS).index(group(x[1])), x[1]["mode"], x[1]["id"]),
    ):
        base = [GROUPS[group(r)], NAMES[r["mode"]], r["id"], r["text"]]
        package = read(source(r)) if r["delivered"] else None
        cmd = package["commands"][0] if package else None
        roles = params(cmd) if cmd else {}
        scene = roles.get("d", {})
        meaning = [r["skill"], (cmd or {}).get("arm"), scene.get("relation")]
        proof = str(source(r)) if package else str(source(r).with_name("analysis.json"))
        summary.append(
            base
            + [KINDS[kind(r)], round(r["ms"], 1)]
            + meaning
            + role(roles.get("s"))
            + role(roles.get("d"))
            + [pos(scene.get("placement_2d")), r["reason"], proof]
        )
        if key not in tests:
            continue
        other = tests[key]
        hints = params(read(source(other))["commands"][0])
        paired.append(
            base
            + [
                round(r["ms"], 1),
                round(other["ms"], 1),
                round(other["ms"] - r["ms"], 1),
                round(other["point_ms"], 1),
                STATUS[roles["s"]["binding_status"]],
                STATUS[hints["s"]["binding_status"]],
                pos(hints["s"]["target_2d"]),
                STATUS.get(scene.get("binding_status")),
                STATUS.get(hints.get("d", {}).get("binding_status")),
                pos(hints.get("d", {}).get("target_2d")),
                str(source(other)),
            ]
        )
    add(
        "审核明细",
        "审核 Task   /   角色独立交接",
        "源物与参照物各自保留语义、当前观测编号和候选中心。坐标为原图归一化 0–1000。空白编号由控制端定位。",
        "样本 模式 编号 用户原句 交接情况 毫秒 技能 手臂 关系 源物或机构 源状态 源ID 源物中心 参照物 参照状态 参照ID 参照中心 最终落点 退回原因 审核文件或诊断路径",
        summary,
        [
            128,
            115,
            78,
            295,
            122,
            82,
            135,
            80,
            90,
            164,
            92,
            72,
            103,
            164,
            95,
            85,
            103,
            103,
            184,
            406,
        ],
    )
    add(
        "补估点对照",
        "完全漏检或属性未匹配   /   是否再看一次照片",
        "同一指令和照片。补看只允许新增候选点，编号和语义保持一致。两次实测耗时差含请求波动，不评价点位质量。",
        "样本 模式 编号 用户原句 直接交接ms 补估点ms 差值ms 图像调用ms 源原状态 源补看状态 源补看中心 目标原状态 目标补看状态 目标补看中心 文件路径",
        paired,
        [128, 115, 77, 295, 117, 94, 94, 115, 97, 110, 110, 110, 129, 129, 405],
    )
