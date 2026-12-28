"""Combine protocol probes, frozen replays and live samples without pooling denominators."""

import json
import statistics
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

root = Path(sys.argv[1])


def read(p):
    return json.loads((root / p).read_text())


def count(p):
    t = ET.parse(root / "regression" / (p + ".xml")).getroot()[0]
    assert t.get("errors") == t.get("failures") == t.get("skipped") == "0"
    return int(t.get("tests"))


before = {r["id"]: r for r in read("regression/single/results.json")}
items = read("final/single/results.json")
assert len(before) == len(items) == 502
for r in items:
    old = before[r["id"]]
    r["before"] = old["passed"]
    r["before_ms"] = old["ms"]
    r["source"] = "final/" + r["source"]
    r["view"] = read(r["source"])["current"].get("result", {}).get("view_needed", False)
names = {
    "single_sim_truth": "纯仿真单任务",
    "single_sim_vision": "仿真真实单任务",
    "single_real": "真机照片单任务",
    "absence": "语义缺失目标",
}
rows = []
timings = []
for suite, name in names.items():
    group = [r for r in items if r["suite"] == suite]
    rows.append(
        [
            name,
            len(group),
            sum(r["passed"] for r in group),
            f"前版通过 {sum(r['before'] for r in group)}，本轮受理 {sum(r['accepted'] for r in group)}。只计快路严格匹配。",
        ]
    )
    timings.append(
        [
            name,
            *[
                round(statistics.median(r[k] for r in group), 2)
                for k in ["before_ms", "ms"]
            ],
            sum(r["view"] for r in group),
        ]
    )
for p, name, desc in [
    (
        "regression/dialogue/results",
        "多轮场景",
        "200 组 HTTP 回放，Qwen 使用归档响应。",
    ),
    (
        "boundary/run",
        "连续任务",
        "每组五次请求。含 30 组跨区、重启、持物续接，使用模拟回执。",
    ),
    (
        "boundary/photo",
        "按需取图",
        "模拟指定实例请求，同一观测复用，限制一次重新取图。",
    ),
    (
        "boundary/photo",
        "视觉放置",
        "与上一行同组。15 组给点，15 组缺图或换图保留语义。",
    ),
    ("state_history/writes/cases", "并发与幂等", "独立 SQLite，模拟事件。"),
]:
    records = read(p + ".json")
    rows.append([name, len(records), sum(r["passed"] for r in records), desc])
for p, name in [("complete", "全量自动测试"), ("targeted", "收尾专项测试")]:
    rows.append(
        [name, count(p), count(p), "全量后补充边界校验，专项覆盖最终变更。两组有重叠。"]
    )
identity = read("identity/comparisons/anchors.json")
for prefix in ["old", "new"]:
    group = [
        r["results"]["F"]["status"] for r in identity if r["scene"].startswith(prefix)
    ]
    rows.append(
        [
            "视觉身份 " + prefix,
            len(group),
            group.count("保持"),
            f"冻结视觉证据重放。误关联 {group.count('误关联')}，待核验 {group.count('待核验')}，缺框 {group.count('缺框')}，重复新建 {group.count('重复新建')}。",
        ]
    )
live = []
for i in range(2):
    for m in ["legacy", "graph"]:
        p = f"live/{m}/{i}.json"
        r = read(p)
        a = r["result"]
        live.append(
            [
                r["text"],
                m,
                round(r["s"], 3),
                a["status"],
                ", ".join(x[0] for x in r["calls"]),
                json.dumps(a["task_skills"], ensure_ascii=False),
                p,
            ]
        )
diff = [r["id"] for r in items if r["passed"] != r["before"]]
report = {
    "version": "4.14",
    "graph_first_default": False,
    "checks": rows,
    "fast_path_changes": diff,
    "binding_median_ms": timings,
    "live": live,
    "dispatch": False,
}
for f, v in [("report", report), ("regression/paired", items)]:
    (root / (f + ".json")).write_text(json.dumps(v, ensure_ascii=False, indent=2))
md = """# Brain V4.14 · 共享图优先的整批任务交接

本轮在隔离实例启用 graph_first，线上配置未切换。推荐先用模拟回执对接控制端。执行中控制端负责维护实际位置、持物和新实例，Brain 等待下一条用户消息。缺失反馈仍待核验。没有外部监控或实际运动。

![架构](architecture.png)

## 实拍与真实 Qwen 27B 对照

同一实拍场景、模拟放置回执、两次用户请求。每版按顺序运行，各一次。未启用语义快路。时间包含本地规划和文件保存，不含实际执行。

|用户要求|版本|秒|结果|模型阶段|
|---|---|---:|---|---|
"""
for t, m, s, status, stages, _, p in live:
    md += f"|{t}|[{m}]({p})|{s}|{status}|{stages}|\n"
md += """
graph 为 V4.14，legacy 为 V4.13。首条复用零食袋 5 和历史目标 1，第二条绑定 3 与 4。两份新计划都要求控制端核验定位。旧版首条要求澄清，第二条已有当前画面。两版交付的定位证据不同，样本量仅一个场景，不估计总体加速比例。

## 回归

|项目|符合或保持|总数|说明|
|---|---:|---:|---|
"""
for name, total, note, why in rows:
    md += f"|{name}|{note}|{total}|{why}|\n"
md += f"""
502 条配对记录中，通过与否变化 {len(diff)} 条。严格匹配核验技能及预期参数，转完整规划也计未命中。图优先复测仍有部分源物或目的物与标注不符，禁止将受理等同于正确。仿真真实和真机单任务共 300 条，受理结果中 {sum(r["view"] for r in items if r["suite"].startswith("single_"))} 条记录了请求画面重新绑定。未受理时可能没有保留该标记。计数不含后续选点，不能据此换算省去的全局感知次数。

|模块|原版中位 ms|图优先中位 ms|受理后可见的取图标记数|
|---|---:|---:|---:|
"""
for name, a, b, v in timings:
    md += f"|{name}|{a}|{b}|{v}|\n"
md += """
两版使用相同冻结观测与指令，实际运行 JEV 和 Stanza。计时包含语义绑定和本地文件写入，不含感知与完整模型回退。早期 graph 目录保留缺框失败记录，修正后以 final 目录为准。身份回放只验证原有关联算法，连续任务与选点用结构化测试输入和合成图验证控制流程，不衡量模型识别或选点精度。

## 交付

- [配置与控制端接口](world_graph_v414.md) · [首次任务](control_examples/task.handoff.json) · [回写记录](control_examples/events.json) · [放回原处](control_examples/return.json)
- [逐条证据](results.xlsx) · [机器可读结果](report.json) · [可编辑架构图](architecture.svg)
"""
(root / "report.md").write_text(md)
