"""Excel input tables assembled solely from the frozen offline run."""

import json

from benchmark45 import getgate, input_context
from score45 import CASES, statistics
from shared45 import MODES, R, read, rows, save

MODE = {"sim_truth": "纯仿真", "sim_vision": "仿真相机", "real": "真机照片"}
MODEL = {"stanza": "Stanza", "06": "0.6B", "4b": "4B"}
HEAD = {"single": "JEV-Single", "original": "JEV-V4.2", "oracle": "指定正确技能"}


def txt(x):
    if x is None:
        return None
    return (
        json.dumps(x, ensure_ascii=False, separators=(",", ":"))
        if not isinstance(x, str)
        else x
    )


def yn(b):
    return None if b is None else "是" if b else "否"


def write(s, rs, jobs):
    sheets = []

    def sheet(name, title, note, heads, values):
        sheets.append(
            {
                "name": name,
                "title": title,
                "note": note,
                "columns": heads.split(),
                "rows": list(values),
            }
        )

    def ids(x):
        return [MODE[x["mode"]], HEAD[x["head"]], MODEL[x["model"]]]

    cs = [x for x in s["coverage"] if x["head"] != "oracle"]
    sheet(
        "参数总览",
        "单任务参数首测  |  150 条指令 × 3 个模式 × 6 条链路",
        "正确要求通过检查且参数全对。误收为受理减正确。选点、干扰指令另计。均用模拟空手，未执行。",
        "运行模式 分类器 填参器 题数 可评 受理 正确 误收 受理正确率 有效命中率",
        (
            ids(x) + [x["n"], x["n"], x["accepted"], x["correct"], x["wrong"]]
            for x in cs
        ),
    )
    sheet(
        "分项检查",
        "从普通抓放到定位预览",
        "特殊位置 20 题。逐级检查参数、点位协议和目标区域。最终通过仅表示离线预览通过，不代表机器人可执行。",
        "模式 分类头 填参器 普通受理数 普通正确数 特殊参数正确 协议通过 命中指定区域 总通过数 总通过率 中文正确数 英文正确数 干扰误收数",
        (
            ids(x)
            + [
                x["ordinary"]["accepted"],
                x["ordinary"]["correct"],
                x["special"]["correct"],
                x["eligible_points"],
                x["special"]["qualified"],
                x["qualified"],
                x["qualified"] / 150,
                x["language"]["zh"]["correct"],
                x["language"]["en"]["correct"],
                x["negatives"]["accepted"],
            ]
            for x in cs
        ),
    )
    sheet(
        "指定技能",
        "固定正确 Task 的独立填参能力",
        "同一份对象表和编译器。此表排除分类器影响，不做额外选点。",
        "模式 分类头 填参器 总数 受理 参数正确 误收 受理正确率 有效命中率",
        (
            ids(x)
            + [
                x["n"],
                x["accepted"],
                x["correct"],
                x["wrong"],
                x["precision"],
                x["effective"],
            ]
            for x in s["coverage"]
            if x["head"] == "oracle"
        ),
    )
    sheet(
        "路由",
        "原有分类头和单 Task 分类头",
        "视觉两模式共享同一文本向量。干扰样本应选择 standard。放行数包括错误放行，正确数包含正确拒绝。",
        "模式 分类头 数据集 总数 原始正确 阈值后正确 放行数 授权后正确",
        (
            [
                MODE[g["mode"]],
                HEAD[g["head"]],
                g["split"],
                g["n"],
                g["raw"],
                g["threshold"],
                g["pass_count"],
                g["authorized"],
            ]
            for g in s["gate"]
        ),
    )
    sheet(
        "独立计时",
        "分类与填参的单并发实测  |  毫秒",
        "每类首题，14 题 × 3 模式 × 3 次。预热后统计通过分类的 72 次。Stanza 与 JEV 并行。排除图片和选点。",
        "填参器 客户端初始化 首次请求 样本数 平均 P50 P95 分类均值 解析均值 绑定或生成均值 三次一致组数 总组数",
        (
            [
                MODEL[m],
                v["load_ms"],
                v["first_ms"],
                v["warm"]["n"],
                v["warm"]["mean"],
                v["warm"]["p50"],
                v["warm"]["p95"],
                v["jev"]["mean"],
                v["parse"].get("mean"),
                v["fill"]["mean"],
                v["stable"],
                v["n_groups"],
            ]
            for m, v in s["performance"].items()
        ),
    )

    def detail(rec):
        for x in rec:
            c = CASES[x["id"]]
            ev = c["modes"][x["mode"]]
            if x["head"] == "oracle":
                grade = (
                    "参数正确" if x["correct"] else "误收" if x["accepted"] else "回退"
                )
            elif x["split"] == "negative":
                grade = "误收" if x["accepted"] else "退出"
            elif x["qualified"]:
                grade = "通过"
            elif x["correct"]:
                grade = "点位未通过"
            elif x["accepted"]:
                grade = "参数误收"
            else:
                grade = "回退"
            gate = (
                {}
                if x["head"] == "oracle"
                else getgate(x["split"], c, x["mode"])[x["head"]]
            )
            yield [
                c["id"],
                c["text"],
                *ids(x),
                grade,
                x["category"],
                c["lang"],
                ev["arms"],
                c["task"],
                x["task"],
                txt(ev.get("expected")),
                txt(x.get("args")),
                txt(x.get("decoded")),
                txt(x.get("diff")),
                x["error"] or None,
                x["stage"],
                x.get("point_key"),
                x.get("obs_id"),
                x.get("evidence"),
                x.get("file"),
                gate.get("raw_task"),
                gate.get("margin"),
                x.get("ms"),
                x.get("compile_ms"),
                (x.get("tokens") or {}).get("prompt_tokens"),
                (x.get("tokens") or {}).get("completion_tokens"),
            ]

    for n, title, sub, part in [
        (
            "同题逐条",
            "首测  |  2,700 条链路记录",
            "视觉预测用本帧编号，映射后才与标注比较。靠近任务按几何或相邻性检查。耗时来自批处理，单位毫秒。",
            lambda x: x["head"] != "oracle" and x["split"] == "eval",
        ),
        (
            "干扰指令",
            "30 条应回退的指令 × 3 个模式 × 6 条链路",
            "未进入单技能预览即退出，不代表完整任务规划成功。",
            lambda x: x["split"] == "negative",
        ),
        (
            "填参逐条",
            "给定正确技能后的 1,350 条填参记录",
            "独立诊断，不加入主链路得分。观测与主测一致，按真实 Task 评测。",
            lambda x: x["head"] == "oracle",
        ),
    ]:
        sheet(
            n,
            title,
            sub,
            "编号 用户原句 模式 分类头 填参器 判定 类别 语言 臂数 应选技能 选用技能 标注参数 本帧输出 映射后输出 差异字段 退出原因 位置处理 选点记录 观测版本 填参证据 预览文件 原始分类 分差 填参毫秒 编译毫秒 输入Token 生成Token",
            detail(x for x in rs if part(x)),
        )
    sheet(
        "选点证据",
        "二维点核验  |  按同帧、同指令和相同绑定去重",
        "原始点为首次生成。独立诊断不补入主测试。点在标注区内不保证绑定正确。图像坐标为 0 至 1000。",
        "编号 任务 模式 类型 来源 固定绑定 首次点 首次命中 协议有效 有效点 区域范围 命中区域 请求数 总耗时毫秒 失败或修正 证据目录",
        (
            [
                j["id"],
                CASES[j["id"]]["text"],
                MODE[j["mode"]],
                j["category"],
                "诊断" if j["diagnostic"] else "链路",
                txt(j["bind"]),
                txt(j["first"]),
                yn(j["first_hit"]),
                yn(j["valid"]),
                txt(j["point"]),
                txt(j["region"]),
                yn(j["hit"]),
                j["count"],
                j["total_ms"],
                txt(j["error"]),
                "visual_placement/jobs/" + j["key"],
            ]
            for j in jobs.values()
        ),
    )
    sheet(
        "连续场景",
        "跨轮复用  |  30 组，每组四轮",
        "两策略共用相同的冻结模型响应。秒数为按实测帧耗时折算的估计。真实固定画面的独立复测见 scene_memory。",
        "序号 场景 模式 首轮 第二轮 第三轮 第四轮 全局次数 局部次数 复用次数 过期绑定拒绝 反馈 全量估计秒 按需估计秒",
        (
            [
                g["key"],
                g["condition"],
                MODE[g["mode"]],
                *g["routes"],
                *[g["routes"].count(t) for t in ("global", "local", "reuse")],
                g["n_rejected_stale_bindings"],
                txt(g.get("injected")),
                g["baseline_ms"] / 1000,
                g["projected_refresh_ms"] / 1000,
            ]
            for g in read(R / "scene_memory/comparisons.json")
        ),
    )
    dev = {c["id"]: c["text"] for c in rows("dev")}
    sheet(
        "提示词开发",
        "四套提示词在 30 条开发指令上的表现",
        "两个模型均冻结 P3。各阶段的小批测试原始响应留在 prompt_comparison 下。",
        "模型 阶段 版本 编号 用户指令 预期 填参 差异 技术错误 耗时毫秒 响应索引",
        (
            [
                MODEL[m],
                p["stage"],
                d["prompt"],
                d["id"],
                dev[d["id"]],
                txt(d["expected"]),
                txt(d["actual"]),
                txt(d["diff"]),
                d["error"],
                d["ms"],
                d["key"],
            ]
            for m, p in s["prompts"].items()
            for d in read(R / "prompt_comparison" / m / p["stage"] / "trial30.json")
        ),
    )
    views = {}
    for c in CASES.values():
        for m in MODES:
            ev = c["modes"][m]
            obs = input_context(c, m)
            key = (m, obs["observation_id"])
            views.setdefault(
                key,
                (
                    [
                        MODE[m],
                        key[1],
                        ev["image"],
                        obs["image_sha256"],
                        obs["latency_ms"] or None,
                    ],
                    obs["objects"],
                ),
            )
    sheet(
        "观测对象表",
        "各模式实际可见的对象表",
        "同一图片在仿真真值与相机模式下可具有不同编号。此表的编号不能跨观测使用。",
        "模式 观测版本 本帧编号 名称 类别 颜色 框 机构状态 支撑属性 原图 哈希 感知毫秒",
        (
            [
                base[0],
                base[1],
                ob["id"],
                ob["label"],
                ob["kind"],
                ob.get("color"),
                txt(ob.get("bbox_2d")),
                txt(ob.get("open_state")),
                ob.get("support"),
                *base[2:],
            ]
            for base, objs in views.values()
            for ob in objs
        ),
    )
    save(R / "workbook.json", {"sheets": sheets})


if __name__ == "__main__":
    write(*statistics())
