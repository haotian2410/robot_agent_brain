"""Regenerate evaluation evidence only from finished measurements."""

import gzip
import json
import math
import os
import statistics
import time
from collections import Counter
from pathlib import Path

from candidate_storage import Budget

r = Path(os.environ["R"]).resolve()
os.chdir(r)
Budget(r).check("report")


def read(p, default=None):
    return json.loads(Path(p).read_text()) if Path(p).exists() else default


def compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def save(file, data):
    t = Path(file + ".tmp")
    t.write_text(data)
    t.replace(file)


def stats(x):
    if not x:
        return {}
    return {
        "mean": round(statistics.mean(x), 4),
        "median": round(statistics.median(x), 4),
        "p95": round(sorted(x)[math.ceil(len(x) * 0.95) - 1], 4),
        "max": round(max(x), 4),
    }


def pct(a, b):
    return f"{a / b:.2%}" if b else "—"


gates = [
    json.loads(line)
    for line in Path("classification/gate.jsonl").read_text().splitlines()
]
test = read("test.json")
eligible = sum(bool(c["expected"]) for c in test)
gate_ok = sum(
    bool(c["expected"]) and g["task"] == c["task"] for g, c in zip(gates, test)
)
gate_bad = sum(
    not c["expected"] and g["task"] != "standard" for g, c in zip(gates, test)
)
summary = [["Brain V4.3", "结果", "项目", "说明"]]
tables = {"验收概览": summary}
results = {}
for folder, split, title in [
    ("parameter_benchmark", "test", "独立集"),
    ("prompt_comparison", "dev", "开发集"),
]:
    cases = read(split + ".json")
    table = [
        [
            "方案",
            "编号",
            "组",
            "原句",
            "对象表",
            "预期 Task",
            "预期参数",
            "JEV",
            "模型原文",
            "实际 Task",
            "问题",
            "判定",
            "回退原因",
            "秒",
            "输入",
            "缓存",
            "实算",
            "输出",
            "输入 ms",
            "生成 ms",
            "Token/s",
            "证据",
        ]
    ]
    for f in sorted(Path(folder).glob("*.gz")):
        try:
            with gzip.open(f, "rt") as src:
                rows = [json.loads(line) for line in src]
        except (EOFError, OSError, json.JSONDecodeError):
            continue
        key = f.name.split(".")[0]
        model, mode, version = key.split("-")
        counts = Counter()
        times = []
        for d in rows:
            i = d["idx"]
            c = cases[i]
            log = d["log"]
            op = d["plan"]
            tm = log.get("timings", {})
            gate = gates[i]["task"] if split == "test" else ""
            correct = d["ok"]
            outcome = (
                ("正确" if correct else "错受理")
                if op
                else ("正确回退" if correct else "未受理")
            )
            if log.get("error") and not log.get("reason"):
                outcome = "技术错误"
            counts[outcome] += 1
            if (
                op
                and split == "test"
                and not c["guarded"]
                and (mode == "joint" or gate == c["task"])
            ):
                counts["good" if correct else "bad"] += 1
            times.append(d["seconds"])
            table.append(
                [
                    key,
                    i + 1,
                    c["group"],
                    c["text"],
                    compact(c["objects"]),
                    c["task"] if c["expected"] else "fallback",
                    compact(c["expected"]),
                    gate,
                    d["raw"],
                    op["skills"][0]["skill"] if op else "",
                    ",".join(d["wrong"]) if op else "",
                    outcome,
                    log.get("reason", log.get("error", "")),
                    round(d["seconds"], 3),
                    log.get("prompt_tokens"),
                    tm.get("cache_n"),
                    tm.get("prompt_n"),
                    log.get("completion_tokens"),
                    tm.get("prompt_ms"),
                    tm.get("predicted_ms"),
                    tm.get("predicted_per_second"),
                    str(f) + "#L" + str(i + 1),
                ]
            )
        a = counts["good"]
        b = counts["bad"]
        results[split + "/" + key] = {
            "n": len(rows),
            "counts": dict(counts),
            "seconds": stats(times),
            "accepted_precision": pct(a, a + b),
            "hit": pct(a, eligible) if split == "test" else None,
        }
    if len(table) > 1:
        tables[title] = table
base = {}
for f in sorted(Path("sim_truth").glob("*/???.json")):
    d = read(f)
    run = f.parent.name
    if "-" in run:
        continue
    if run == "baseline":
        run = "V4" if d["mode"] == 0 else "V4.1"
    base.setdefault(run, []).append(d["seconds"])
base = {k: stats(v) for k, v in base.items()}
mem = read("memory/scores.json", {})
quick = {
    n: sum(x["status"] == "ready" for x in read(f"regression/quick-{n}.json"))
    for n in ["fixture", "corrected"]
}
visual = {}
for kind in ["single", "multi"]:
    fs = list(Path("visual_placement", kind).glob("*/input.json"))
    visual[kind] = {
        "tested": len(fs),
        "preview": sum(
            bool(read(f.parent / "manifest.json", {}).get("visual_placement"))
            for f in fs
        ),
        "distinct": len({read(f)["sha256"] for f in fs}),
    }
audit = read("storage_audit.json")
disk = {
    "peak_GiB": round(max(x["used"] for x in audit) / 2**30, 3),
    "min_free_GiB": round(min(x["free"] for x in audit) / 2**30, 3),
    "weights_present": int(Path("candidate.gguf").exists()),
    "verified": [x["stage"] for x in audit if "verified" in x["stage"]],
}
tests = Path("regression/final.log").read_text().splitlines()[-1]
now = time.strftime("%F %T")
finished = sum(x["n"] == 520 and k.startswith("test/") for k, x in results.items())
summary.extend(
    [
        [
            "更新于",
            now,
            "未改变线上配置",
            "独立集已完成 " + str(finished) + " / 7 个参数实验",
        ],
        [
            "JEV 上限",
            pct(gate_ok, eligible),
            f"{gate_ok} / {eligible} 简单任务",
            "另有 " + str(gate_bad) + " 条本应回退的指令获放行",
        ],
        ["回归", tests.split(",")[0], "自动化测试", tests],
        ["浏览器", "登录受阻", "历史指令分类回放 354 轮", "不计为浏览器执行成功"],
        [
            "磁盘峰值",
            disk["peak_GiB"],
            "GiB，含单份预分配权重",
            "采样最低剩余 " + str(disk["min_free_GiB"]) + " GiB",
        ],
    ]
)
md = [
    "# Brain V4.3 规划对照",
    f"更新于 {now}。独立集完成 {finished}/7。保留原流程，候选仅离线规划。",
    "## 是否保留 JEV",
    f"五分类在 {eligible} 条简单请求中正确放行 {gate_ok} 条，命中上限 {pct(gate_ok, eligible)}。另有 {gate_bad} 条复杂请求获放行。现有门槛无法达到 80% 有效命中。完整规划四分类保留。",
    "## 独立集",
    "每项先单测填参。指定方案按相同样本的真实 JEV 结果筛选，自主方案直接选技能，均排除标记为依赖记忆的样本。表中耗时只计参数调用及本地校验，未包含完整回退。",
    "|模型与路径|受理正确|受理错误|受理精度|有效命中|平均秒|P95 秒|",
    "|---|---:|---:|---:|---:|---:|---:|",
]
for k, x in results.items():
    if not k.startswith("test/"):
        continue
    a, b = [x["counts"].get(t, 0) for t in ["good", "bad"]]
    md.append(
        f"|{k[5:]}|{a}|{b}|{x['accepted_precision']}|{x['hit']}|{x['seconds']['mean']}|{x['seconds']['p95']}|"
    )
    summary.append(
        [
            k[5:],
            x["accepted_precision"],
            "命中 " + x["hit"],
            f"受理正确 {a} · 错误 {b} · 均值 {x['seconds']['mean']} s",
        ]
    )
md += [
    "## 选型与部署",
    "不启用未达标的候选。现有 27B 继续处理完整规划。独立 CPU 模型和现有 GPU 服务只比较部署收益。CUDA 初始化失败，未取得同卡对照。",
    "## 服务层耗时",
    "三句各三次，包含模型和回退，单位秒。测试适配器不驱动机器人。",
    compact(base),
    "## 回归与边界",
    tests,
    "历史矩阵 175 组 354 轮只回放分类，隔离浏览器停在登录页。快捷静态核验分别为 "
    + compact(quick)
    + "，每份 90 条。",
    "多轮 " + compact(mem),
    "视觉预览 " + compact(visual) + "。使用归档照片与对象表，不证明真实货架泛化。",
    "开发集与独立集部分句式相近。模型原始输出与规则拒绝分别留存，未据此宣称实际运动成功。",
    "## 存储审计",
    compact(disk),
    "[架构图](architecture.svg) · [逐条结果](results.xlsx) · [审计](storage_audit.json)",
]
metrics = {}
perf = [
    [
        "方案",
        "并发客户",
        "总秒",
        "次数",
        "平均秒",
        "中位秒",
        "P95 秒",
        "最大秒",
        "技术错误",
        "重复一致",
        "证据",
    ]
]
for f in sorted(Path("performance").glob("*.rss")):
    samples = [
        list(map(float, row.split()))
        for row in f.read_text().splitlines()
        if len(row.split()) == 3
    ]
    if len(samples) < 2:
        continue
    metrics[f.stem] = {
        "peak_rss_GiB": round(max(row[2] for row in samples) / 2**30, 3),
        "cpu_pct": round(
            (samples[-1][1] - samples[0][1])
            * 100
            / os.sysconf("SC_CLK_TCK")
            / (samples[-1][0] - samples[0][0]),
            1,
        ),
    }
for f in sorted(Path("performance").glob("*.jsonl")):
    first = {}
    for n, line in enumerate(f.read_text().splitlines()):
        if not line.endswith("}"):
            continue
        rec = json.loads(line)
        rows = rec["results"]
        s = stats([x["seconds"] for x in rows])
        if n == 0:
            first = {x["index"]: x["raw"] for x in rows}
        perf.append(
            [
                f.stem,
                rec["clients"],
                round(rec["wall"], 2),
                len(rows),
                *s.values(),
                sum(
                    x["log"].get("error")
                    in ["ReadTimeout", "ConnectError", "HTTPStatusError"]
                    for x in rows
                ),
                sum(bool(x["raw"]) and x["raw"] == first.get(x["index"]) for x in rows),
                str(f),
            ]
        )
if len(perf) > 1:
    tables["排队与重复"] = perf
calls = [["方案", "指令", "秒", "状态", "候选", "回退原因", "模型调用序列", "证据"]]
for p in sorted(Path("sim_truth").glob("*/???.json")):
    if "-" in p.parent.name:
        continue
    d = read(p)
    g = d["result"]["metrics"].get("direct_router") or {}
    calls.append(
        [
            p.parent.name
            if p.parent.name != "baseline"
            else ("V4" if d["mode"] == 0 else "V4.1"),
            d["text"],
            round(d["seconds"], 3),
            d["result"]["outcome"],
            g.get("outcome"),
            g.get("reason"),
            ",".join(x["stage"] for x in d["calls"]),
            str(p),
        ]
    )
tables["服务回退"] = calls
tables["JEV"] = [["编号", "原句", "目标", "分类", "分差", "毫秒", "证据"]] + [
    [
        i + 1,
        c["text"],
        c["task"] if c["expected"] else "standard",
        g["task"],
        round(g["log"].get("margin", 0), 4),
        round(g["log"]["elapsed_seconds"] * 1000, 2),
        "classification/gate.jsonl#L" + str(i + 1),
    ]
    for i, (c, g) in enumerate(zip(test, gates))
]
if mem:
    import runpy

    tables["多轮记忆"] = runpy.run_path(str(r / "memscore.py"))["detail"]
aligned = Path("regression/aligned.jsonl")
if aligned.exists():
    arr = [json.loads(x) for x in aligned.read_text().splitlines() if x.endswith("}")]
    if arr:
        tables["三模式"] = [
            ["模式", "原句", "预期", "分类", "对象表", "模型原文", "证据"]
        ] + [
            [
                x["mode"],
                x["text"],
                x["expected"],
                x["task"],
                compact(x["objects"]),
                x["raw"],
                x["source"],
            ]
            for x in arr
        ]
points = [["任务", "指令", "来源", "状态", "问题", "证据"]]
for f in sorted(Path("visual_placement").glob("*/*/input.json")):
    v = read(f)
    b = read(f.parent / "manifest.json", {})
    points.append(
        [
            f.parent.parent.name,
            v["instruction"],
            v["sha256"][:12],
            b.get("status", "未生成"),
            read(f.parent / "diagnostic.json", {}).get("error"),
            str(f.parent),
        ]
    )
if len(points) > 1:
    tables["视觉选点"] = points
md += [
    "## 性能及适用范围",
    f"CPU 以单核为 100%，RSS 为进程采样峰值。{compact(metrics)}",
    "4、8 个客户共用单推理槽，测量排队开销。未采集独立 GPU 显存、KV 缓存及纯 Python 编译耗时。三模式使用存档对象表，未重新进行全局感知。",
    "开发集以正确受理数减去两倍错误受理数排序。指定填参记录先提供预期 Task，拒绝集提供干扰 Task。自主路径允许模型选技能。受理按统一协议及对象校验结果计算，未通过后续执行授权的错误仍保留，不作为实际下发。",
    "## 候选与回退",
    "新参数 light_prompt 可选 P0、P1、P2，light_route 可选 jev、joint。仅在已有轻量模型配置下参与规划。默认 P0 和 jev。清空轻量权重配置恢复 V4.1。V4.2 的源码、配置、分类权重及报告保存在 backup。",
]
for name, values in base.items():
    if name == "V4.1" or "V4.1" not in base:
        continue
    improvement = 1 - values["mean"] / base["V4.1"]["mean"]
    md.append(
        f"{name} 服务样本均值 {values['mean']:.3f} 秒，较 V4.1 变化 {-improvement:+.1%}。样本仅三条独立指令各重复三次。"
    )
md.extend(["## 错误分布", "错受理按字段累计，同一请求可出现多个错误。"])
for name, x in results.items():
    if not name.startswith("test/"):
        continue
    wrong = Counter(
        k
        for t in tables["独立集"][1:]
        if t[0] == name[5:] and t[11] == "错受理"
        for k in t[10].split(",")
    )
    md.append(name[5:] + " " + compact(wrong))

selection = {}
if finished == 7:
    review = read("model_comparison/review.json", {})
    selection = review.get("selection", {})
    md[2:2] = review.get("md", [])
    summary.extend(review.get("summary", []))
    tables["服务统计"] = [
        ["方案", "平均秒", "中位秒", "P95 秒", "最大秒", "较 V4.1", "回退次数"]
    ] + [
        [
            k,
            *v.values(),
            f"{v['mean'] / base['V4.1']['mean'] - 1:+.1%}",
            sum(line[0] == k and line[4] == "fallback" for line in calls[1:]),
        ]
        for k, v in base.items()
    ]
    tables["快捷静态"] = [["来源", "场景", "快捷编号", "原句", "问题"]] + [
        [name, x["id"], x["key"], x["text"], x["status"]]
        for name in quick
        for x in read(f"regression/quick-{name}.json")
    ]
    tables["历史路由"] = [["来源", "场景", "轮次", "原句", "路由", "任务"]] + [
        [x["suite"], x["session"], x["turn"], x["text"], x["domain"], x["task"]]
        for x in read("regression/replay.json")
    ]

save("report.md", "\n\n".join(md).replace("|\n\n|", "|\n|") + "\n")
save(
    "report.json",
    json.dumps(
        {
            "updated": now,
            "completed": finished,
            "selection": selection,
            "results": results,
            "resources": metrics,
            "service": base,
            "memory": mem,
            "visual": visual,
            "storage": disk,
            "tests": tests,
            "quick": quick,
            "jev": {"correct": gate_ok, "total": eligible, "false_accept": gate_bad},
        },
        ensure_ascii=False,
        indent=2,
    ),
)
save("sheets.json", compact(tables))
