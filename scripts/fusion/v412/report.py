"""Report the frozen trials without mixing offline and live success definitions."""

import json
import math
import statistics
import sys
from pathlib import Path
from xml.etree import ElementTree

from robot_agent_brain.v4.vision import write


def build(out):
    def read(key):
        return json.loads((out / (key + ".json")).read_text())

    replay = read("regression/replay/summary")
    visual = read("visual_memory/summary")
    cases = []
    for folder in (
        "navigation_cases",
        "visual_memory",
        "state_history/roles",
        "state_history/writes",
        "regression/replay",
    ):
        cases.extend(read(folder + "/cases"))
    groups = {}
    for name in sorted({r["suite"] for r in cases}):
        data = [r for r in cases if r["suite"] == name]
        wall = sorted(r["ms"] for r in data)
        groups[name] = {
            "count": len(data),
            "passed": sum(r["passed"] for r in data),
            "p50_ms": round(statistics.median(wall), 2),
            "p95_ms": round(wall[math.ceil(0.95 * len(wall)) - 1], 2),
            "failures": [r["id"] for r in data if not r["passed"]],
        }
    nav = groups["navigation"]
    runs = []
    for sub in (
        "navigation_first",
        "navigation_second",
        "navigation_third",
        "navigation_cases",
    ):
        data = read(sub + "/cases")
        runs.append(
            {
                "folder": sub,
                "passed": sum(r["passed"] for r in data),
                "total": len(data),
            }
        )
    suite = ElementTree.parse(out / "regression/verified.xml").find("testsuite")
    tests = {k: int(suite.get(k)) for k in ("tests", "failures", "skipped", "errors")}
    tests["passed"] = tests["tests"] - sum(
        tests[k] for k in ("failures", "skipped", "errors")
    )
    examples = read("control_examples/complete")
    check = read("control_examples/restart")
    assert (
        check["identical_state"]
        and examples["origin"] == examples["returned_to"]
        and not examples["executed"]
    )
    source = read("regression/replay/confirmed/single/results")
    current = read("regression/post/single/results")
    assert len(current) == 502
    differences = [
        a["id"]
        for a, b in zip(source, current, strict=True)
        if any(a[k] != b[k] for k in ("id", "accepted", "passed", "detail"))
    ]
    assert not differences
    measured = [
        json.loads(p.read_text())["ms"]
        for p in (out / "visual_memory/global").glob("*/result.json")
    ]
    snapshot = {
        "version": "V4.12",
        "branch_base": "283c6e175a960cc975c152bc66cc44d8961e1fcd",
        "counts": groups,
        "rows": len(cases),
        "controller": "loopback mock only",
        "motion": False,
        "autotests": tests,
        "roundtrip": examples,
        "restart": check,
        "navigation_iterations": runs,
        "visual": visual,
        "global_inventory": {
            "new_calls": len(measured),
            "p50_ms": round(statistics.median(measured), 2),
        },
        "regression": replay,
        "reverified_502_differences": differences,
        "timing": "Only navigation includes new planner inference. Other group latencies are replay or state validation. Do not combine rates.",
    }
    write(out / "report.json", snapshot)
    lines = f"""# Brain V4.12 共享物体状态图联调报告

**可交给控制端做接口联调。** 新契约在 R1 显式启用。控制端旧版 /brain 仍需 task 和 targets，实机执行和导航接入留给控制端。所有新交接均为预览，运动下发 0 次。未替换当前服务。

[控制端联调包](control_kit.zip) · [任务契约](task_handoff_api.md) · [图读写接口](world_graph_api.md) · [逐条记录](results.xlsx) · [机器可读统计](report.json) · [架构图](architecture.svg)

## 实际联调

使用隔离 Brain 18841、模拟接收器 18842、独立 SQLite、本机 27B 与原 JEV。桌面照片来自 R000_036，货架为 [独立实拍照片](https://commons.wikimedia.org/wiki/File:Bed_Bath_Beyond_Miracle_Marketplace_-_Empty_shelves.jpg)。模拟端提供货架标注和重定位对应关系。两张照片用于模拟两个区域，未验证真实导航轨迹、深度、IK 或碰撞。

| 步骤 | 实测结果 | 证据 |
|---|---|---|
| 用户要求把桌子上的饮料放到货架上 | 全局建图后系统实际提问“桌子上的饮料是指易拉罐吗？” | [原始回复](control_examples/turn1.result.json) · [编号图](control_examples/turn1.numbered.png) |
| 模拟用户回复“对，就是桌上的易拉罐。” | 相同图复用。只生成一个 PickAndPlace，4 号易拉罐到 1 号货架，目标待重新定位。图版本 6 | [任务](control_examples/turn1b.task.json) · [模拟接收](control_examples/turn1b.mock1.json) |
| 模拟抓取、跨区、重新定位 | 当前持有 4 号。货架观察编号 6 对应稳定 ID 1。VLM 在 960×720 新视野给出千分坐标 [340,540]、像素 [326,388]，仅供控制端复核 | [选点](control_examples/suggested.png) · [原始数据](control_examples/placement.result.json) |
| 模拟确认放置 | 图版本 10，手已空，4 号在 1 号上，保留前一支撑面 5 号。旧点请求返回 HTTP 409 | [图](control_examples/placed.json) · [历史](control_examples/history.json) |
| 用户要求把刚才的饮料放回原来的地方 | 无新图，单个 PickAndPlace 从 4 号到 5 号桌面。仅生成预测，位置仍在货架 | [返还任务](control_examples/turn2.task.json) · [本轮记忆](control_examples/turn2.operation_memory.json) |
| 两端重启 | 图、任务和回执保持一致。重复投递返回原收据，旧版本新请求与同 ID 异内容均返回 409 | [重启记录](control_examples/restart.json) |
| 新会话要求放到展示柜第二层的空位 | JEV 和 Stanza 复用图中 4 号。没有展示柜实例，传空 ID、目标名称、原文、待定位及待选点标志。模拟端只查询 4 号 | [任务](control_examples/missing.task.json) · [收据](control_examples/missing.mock.json) |

初次联调曾在补充确认时失去视野外的货架，详见 [初次任务](control_first/turn1b.task.json)。新版检索会纳入澄清前的目标，尚未编译出技能的轮次也可以恢复历史参照物。首轮饮料名称仍引发一次澄清，未将补充后成功记作首轮直达。

## 各项验证

共 {len(cases)} 条分类记录。各专项口径不同，另有上方实拍联调及下方自动测试。

| 专项 | 结果 | 统计范围 |
|---|---:|---|
| [跨区域导航与续接](navigation_cases/cases.json) | {nav["passed"]}/30 | 真实 27B 规划，模拟观测、抓放及导航回执。10 组跨区、10 组持物、10 组返还。P50 {nav["p50_ms"] / 1000:.2f} 秒，P95 {nav["p95_ms"] / 1000:.2f} 秒 |
| [连续场景](visual_memory/summary.json) | {visual["passed"]}/30 | 120 帧，25 张不同照片。验证旧像素失效、静止复用和模拟事件。身份延续另算 |
| [未知目标、持物、历史恢复](state_history/roles/cases.json) | 40/40、30/30、40/40 | 注入结构化技能提案，检查绑定、澄清、状态和重启，不含模型理解准确率 |
| [并发与回写](state_history/writes/cases.json) | 50/50 | SQLite 去重、写冲突、顺序、部分成功、机器人隔离和预测隔离 |
| [历史缺失目标](regression/replay/README.md) | 45/52 严格一致 | 46 条受理，原 R1 为 42 条。6 条源物有多个候选转完整规划，N051 把盖子绑定为可见瓶盖，与原待定位语义有差异 |
| [纯仿真、仿真真实、真机单 Task](regression/replay/summary.json) | 132、91、86 / 各 150 | 快路受理 132、121、118 条。严格命中合计 309/450，与 R1 同输入逐条一致。后两种模式另有 30、26 条仅语义，真机还有 6 条无法按旧图框核验。回退后的完整链路不在该指标内 |
| [多轮回放](regression/replay/cases.json) | 200/200 一致 | 400 轮，86 组跨重启。真实 HTTP 及临时场景，339 次生成请求逐项比对后使用历史 Qwen 回复。含 11 次符合预期的失败，不能解释为所有用户任务均完成 |
| [Brain 全量测试](regression/verified.log) | {tests["passed"]} 通过 | {tests["failures"]} 失败，{tests["errors"]} 错误，{tests["skipped"]} 跳过，启用 R1 的 OLS 回归数据 |

最后一次代码整理后另复核了 502 条快路结果、110 条结构化提案，受理、判定与退出原因未发生变化。回放中有 7 个原 R1 省略名词的解析索引异常，被既有回退捕获，未下发。详见 [诊断](regression/replay/technical.json)。本轮保留纯仿真原有语义路径。

## 视觉身份与耗时

- 新调用 27B 盘点 {len(measured)} 张不同原图，含实拍联调额外桌面图，盘点中位数 {statistics.median(measured) / 1000:.2f} 秒。连续场景按原图哈希复用这批新输出。120 帧中 60 帧需全局感知，60 帧复用，累计少 50% 感知调用。复用本地处理中位 {visual["reuse_wall_median_ms"]:.1f} 毫秒。按单图测时折算感知总计约 {visual["projected_full_s"]:.1f} → {visual["projected_adaptive_s"]:.1f} 秒，未做两条全链路实时计时。
- 静止帧 78/78 保持身份。动态标注 28 个中，6 个保持原 ID、6 个新建 ID、11 个待确认、5 个缺少匹配证据。未观测到明确误继承，但目前无法保证动态跨视角重识别。建议导航后由控制端提交经确认的对应关系，证据不足时保留语义。
- RGB-19 的 B000_037 抽屉被判断为木盒，缺少可靠开合状态，模拟机构操作未通过。局部裁剪分支已用合成变化单测验证，这批原始帧只触发全局识别或直接复用。

## 调整记录和接入边界

跨区域 30 条为同一批开发复测。各轮保留原始文件，依次为 {"、".join(str(i["passed"]) + "/30" for i in runs)}。首次失败集中于额外描述字段与错误反问。分离关系和视觉放置协议，并补全恢复语义后发现模型凭空附加距离。第三轮先核对原文证据，随后把数值字段的可用范围限制在原文存在相应单位证据的任务。最终检查额外距离，早期轮次判分更宽。没有独立盲测结论。

默认配置不加载共享图。启用时使用工作区授权和每台机器人独立身份，仿真真实按会话和场景代际绑定。若场景 ID 与版本均未变化却重置，应由调用方更新 scene_generation。切换对话不清除真机物理状态。共享图内的观测与执行反馈分开记账，导航后旧像素不能继续选点。控制端须在后续接入中实现新版轻量任务接收、图查询、重新定位与关键步骤回写。回退时停用独立实例即可。

[图 Schema](world_graph.schema.json) · [事件 Schema](world_event.schema.json) · [Task Schema](task_handoff.schema.json) · [完整统计](report.json) · [架构 PNG](architecture.png)
"""
    (out / "report.md").write_text(lines)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
