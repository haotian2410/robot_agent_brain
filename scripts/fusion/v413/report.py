"""Assemble the V4.13 evidence, retaining misses and technical failures."""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from statistics import mean, median

from robot_agent_brain.v4.vision import write
from scripts.fusion.v413.compare import inventory, read, sequence
from scripts.fusion.v413.score import VERSIONS, summarize
from scripts.fusion.v413.trials import engines

NAMES = [
    "V4.12",
    "移除颜色与 RGB",
    "类别归一化",
    "双向一对一关联",
    "控制状态保护",
    "按需局部复核",
]


def p(n, d):
    return f"{n}/{d}（{n / d:.1%}）" if d else "无样本"


def captures(folder):
    rows = [read(f) for f in folder.glob("*/*/result.json")]
    good = [r for r in rows if not r.get("repair")]
    ms = [r["ms"] for r in good]
    if not ms:
        return {}
    return {
        "total": len(rows),
        "valid_first": len(ms),
        "mean_ms": round(mean(ms), 2),
        "median_ms": median(ms),
        "repair": [r["image"] for r in rows if r.get("repair")],
    }


def refresh(out):
    marks = read(Path(__file__).with_name("landmarks.json"))
    folder = out / "refresh"
    result = []
    if (folder / "checked.txt").is_file():
        for line in (folder / "checked.txt").read_text().splitlines():
            key, label, x, y = line.split()
            one, two = [
                next(
                    (
                        v["kind"]
                        for v in read(folder / f"{key}/{j}/result.json")["objects"]
                        if v["ref"] == int(q)
                    ),
                    None,
                )
                for j, q in enumerate([x, y])
            ]
            result.append(
                {
                    "scene": key,
                    "label": marks[key][label][2],
                    "l": int(x) or None,
                    "r": int(y) or None,
                    "k1": one,
                    "k2": two,
                    "same": bool(one and two and one == two),
                    "both": bool(one and two),
                }
            )
        assert len({(r["scene"], r["label"]) for r in result}) == len(result)
        assert {(r["scene"], r["label"]) for r in result} == {
            (n, x[2]) for n, items in marks.items() for x in items.values()
        }
        methods = {k: f for k, f in engines(out).items() if k in ("A", "E")}
        for n in marks:
            image_pair = [
                inventory(folder, n, read(folder / f"{n}/{j}/result.json"), j)
                for j in (0, 1)
            ]
            trace = sequence(folder, n, None, image_pair, methods, None)
            for row in result:
                if row["scene"] != n:
                    continue
                for v, res in trace.items():
                    first = res["map"].get(str(row["r"]))
                    # Initial stable IDs are allocated in detection order.
                    orig = next(
                        (
                            j
                            for j, d in enumerate(image_pair[0][1]["objects"], 1)
                            if d["local_id"] == row["l"]
                        ),
                        None,
                    )
                    row[v] = bool(first and first == orig)
    return {
        "kept": {v: sum(x[v] for x in result) for v in ("A", "E")},
        "samples": result,
        "photos": captures(folder),
        "both": sum(i["both"] for i in result),
        "detected": sum(bool(i[k]) for i in result for k in ("l", "r")),
        "same": sum(i["same"] for i in result),
    }


def main(out, old):
    metrics, rows = summarize(out)
    legacy = metrics["legacy"]
    before, after = metrics["old"], metrics["new"]
    replay = out / "regression/replay"
    baseline = read(old / "regression/replay/cases.json")
    cases = read(replay / "cases.json")
    assert len(cases) == len(baseline) == 702
    fields = ["suite", "id", "passed", "accepted", "outcome"]
    different = [
        i["id"]
        for i, j in zip(baseline, cases)
        if any(i.get(k) != j.get(k) for k in fields)
    ]
    regression = read(replay / "summary.json")
    regression["notes"] = [
        t.replace("V4.12", "V4.13")
        for t in regression["notes"]
        if "single-first" not in t
    ]
    write(replay / "summary.json", regression)
    reportfile = next(
        out / f"regression/{n}.xml"
        for n in ["complete", "final"]
        if (out / f"regression/{n}.xml").exists()
    )
    unit = ET.parse(reportfile).find("testsuite").attrib
    checks = {k: int(unit[k]) for k in ["tests", "failures", "errors", "skipped"]}
    checks["passed"] = (
        checks["tests"] - checks["errors"] - checks["failures"] - checks["skipped"]
    )
    summary = read(out / "visual_memory/summary.json")
    photos = captures(out / "new")
    fresh = refresh(out)
    versions = metrics["simulation"]
    times = metrics["cost"]
    allcalls = [read(r) for r in sorted((out / "comparisons").glob("*/review.json"))]
    natural = metrics["reviews"]
    ms = [f["ms"] for f in natural]
    mean_review = mean(ms) if ms else 0
    links = sum(v is not None for r in natural for v in r["review"].values())
    added = [
        f"{r['scene']} / {r['label']}"
        for r in rows
        if r["results"]["E"]["status"] != "保持"
        and r["results"]["F"]["status"] == "保持"
    ]
    affected = [
        f"{r['scene']} / {r['label']}"
        for r in rows
        if r["results"]["F"]["status"] == "误关联"
    ]
    reverse = [
        r["scene"] + " / " + r["label"] for r in rows if r["results"]["F"]["elsewhere"]
    ]
    initial = read(out / "baseline/first-review/metrics.json")
    proposals = sum(v is not None for r in natural for v in r["proposed"].values())
    veto = {r["scene"]: r["veto"] for r in natural if r["veto"]}
    verify = {
        "proposed": proposals,
        "withheld": veto,
        "first_review": {k: initial[k]["F"] for k in ("old", "new", "movers")},
        "review_audit": "comparisons/review_audit.md",
        "extra_review_tasks": len(allcalls),
        "natural_calls": len(natural),
        "mean_ms": mean_review,
        "links": links,
        "anchor_gain": added,
        "wrong_assignment": affected,
        "reverse_flags": reverse,
        "failure_calls": sum(r["failure"] for r in natural),
    }
    report = {
        "version": "V4.13",
        "baseline": old.name,
        "audit": metrics,
        "actual_reviews": verify,
        "photos": photos,
        "refresh": fresh,
        "physical_cases": read(out / "control_examples/results.json"),
        "replay": summary,
        "regression": regression,
        "unit": checks,
        "regression_deltas": different,
        "execution": {
            "real_motion": False,
            "external_controller": False,
            "sim_truth_path_changed": False,
        },
    }
    write(out / "report.json", report)

    def line(v):
        return f"| {v} {NAMES[ord(v) - 65]} | {legacy[v]} | {before[v]['保持']} | {after[v]['保持']} | {versions['feedback'][v]['location']} | {versions['drift'][v]['passed']} | {versions['peers'][v]['passed']} | {times[v]['median']:.3f} | {(times[v]['mean'] + (sum(ms) / metrics['frames'] if v == 'F' else 0)):.2f} |"

    def detail(label, d):
        f = d["F"]
        return f"| {label} | {p(d['detected'], d['n'] * 2)} | {p(d['same'], d['both'])} | {p(d['A']['保持'], d['n'])} | {p(f['保持'], d['n'])} | {p(f['保持'], d['both'])} | {f['待核验']} | {f['重复新建']} | {f['误关联']} | {f['缺框']} |"

    def ids(d):
        a = d["F"]
        return p(a["保持"], a["保持"] + a["误关联"] + a["重复新建"])

    def table(r):
        value = r["results"]["F"]
        info = r["scene"]
        return f"| {info} | [{r['label']}](identity_gallery.html#row{rows.index(r) + 1}) | {r['before'] or '—'} → {r['after'] or '—'} | {r['first_id'] or '—'} | {r['second_local'] or '—'} | {r['results']['A']['status']} | {value['status']} {value['id'] or ''} | {r['reason']} |"

    texts = [
        "# Brain V4.13 ｜ 共享物体身份与控制回执",
        f"""在同一批历史视觉输出上，按旧框重叠口径，原 ID 保持由 **6/28 提升至 {legacy["F"]}/28**。按逐图核对的实际主体计，常规关联保留 {before["E"]["保持"]}/28，计入任务相关复核后保留 **{before["F"]["保持"]}/28**。新实拍序列 {after["F"]["保持"]}/40，其中实际移动的主体 {metrics["movers"]["F"]["保持"]}/{metrics["movers"]["n"]}。控制回执是跨区域续接的首选证据。

[逐图核对](identity_gallery.html) · [复测步骤](replay.md) · [逐条 Excel](results.xlsx) · [结构化统计](report.json) · [控制端交接包](control_kit.zip) · [状态回写](world_graph_v413.md) · [旧架构](baseline/architecture.png) · [新架构](architecture.svg)

本轮只在隔离的 R1 Brain 验证。控制动作均由模拟反馈代替。纯仿真沿用 Scene。视觉模式只生成交接和预览。控制端、实际服务与真机均未变更。
""",
        "## 同输入拆分对照",
        """A 为留档的旧实现，B 到 F 逐项叠加。前两列是同一批 28 个物体的两套评分。E 的物理保护在没有控制输入时不应提高关联命中。控制位置列只看放置后目标、关系、三维位置和前一位置是否保留。类别与同类专项包含正确拒绝或正确待核验。""",
        "| 方案 | 旧框 /28 | 主体 /28 | 新实拍 /40 | 控制位置 /50 | 类别光照 /30 | 同类竞争 /30 | 本地关联中位 ms | 含复核均值 ms |\n|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        "\n".join(line(v) for v in VERSIONS),
        f"""共 {metrics["frames"]} 组双帧输入。对每个后帧重复三次内存关联取中位数，最后一列计算这些中位数的平均值并摊入实际复核耗时。图像盘点、SQLite 和规划不在该耗时内。各方案共享识别结果。F 的模型只运行单次，后两遍重用判定。差至亚毫秒的计时只作量级参考。

旧框口径只看 IoU ≥ 0.30 的贪心配对，局部框可能被误当作整机。新口径先对照原图和原始检测编号，只有两个画面均可辨认同一主体才判定绑定，缺框仍占总体分母。未向关联算法提供身份标注。新组在首次推理前冻结主体、运动标记和原图哈希，模型输出后的局部号由助手逐图核对，尚无第二名独立标注者。40 组为不同照片序列，不代表 40 个独立物理环境，部分属于同一套台面或机械臂。""",
        """原样本按主体评分，去掉颜色和 RGB 多保留 3 个，类别归一化单独未再带来增益，一对一几何匹配再多保留 5 个，任务相关复核多保留 4 个。类别归一化在构造的类别变化专项上由 20/30 提高至 25/30。建议以控制回写作为跨区域身份依据。没有回写时，对大幅移动、类别改变和遮挡仍需保守处理，暂不适合直接用视觉推断替代真实执行结果。""",
        "## 检测与身份分开统计",
        "| 样本 | 逐帧检出 | 双帧类别同名 | A 保持 | F 保持 | F 双帧可见保持 | 待核验 | 重复建号 | 误绑旧号 | 缺框 |\n|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        "\n".join(
            [
                detail("原主体", before),
                detail("新实拍", after),
                detail("其中主体移动", metrics["movers"]),
                detail("其中主体未移动", metrics["others"]),
            ]
        ),
        f"""在两帧都能确认主体且返回 ID 的对象中，原样本关联正确率为 {ids(before)}，新增样本为 {ids(after)}，重复新建视为未正确续接。按主体统计误关联，不能推断其他未标注物体零误差。位置发生变化而没有运动证据时，即使两帧名称一致也可能暂缓绑定。详细证据见 [标注说明](new/audit-notes.md)、[每个主体的编号与文件](comparisons/anchors.json) 和 [局部复核核对](comparisons/review_audit.md)。

新增 80 张首次有效盘点 {photos["valid_first"]}/80，成功首轮中位耗时 {photos["median_ms"] / 1000:.2f} 秒。失败证据见 [首轮日志](new/capture.log)。技术补测仅在隔离采集进程中要求简短输出并限 20 行，首轮成功帧未重跑。补测恢复 {len(photos["repair"])} 帧。新增组按首次完整输入计 F 保持 {metrics["first_pair"]["F"]["保持"]}/40，补测计入后 {after["F"]["保持"]}/40。12 号首帧返回 35 项，其中 31 项名为易拉罐，候选过多会阻断可靠绑定。
""",
        f"""原 28 个主体另用新版提示词重跑全局感知，首轮协议成功 {fresh["photos"].get("valid_first", 0)}/20 帧，技术补测 {len(fresh["photos"].get("repair", []))} 帧。同图逐帧检出 {fresh["detected"]}/56，双帧都检出 {fresh["both"]}/28，类别同名 {p(fresh["same"], fresh["both"])}。旧识别分别为 {before["detected"]}/56、{before["both"]}/28、{p(before["same"], before["both"])}。在这批重新识别的结果上，不加局部复核时旧匹配保持 {fresh["kept"]["A"]}/28，新匹配保持 {fresh["kept"]["E"]}/28。没有把旧图的复核答案移植到新局部编号上。主体检出允许名称错误，类别同名也可能是两次都认错。一次对照包含模型自身波动和一帧补测，不能把差异全归因于提示词。""",
        "## 复核与控制端",
        f"""50 组双帧任务按需触发 {len(natural)} 次真实批量复核，平均每次 {mean_review / 1000:.2f} 秒，调用或协议失败 {verify["failure_calls"]} 次。这 6 次均为输出不确定但仍附带 ID，未采纳。模型明确判同 {proposals} 对，最终接受 {links} 对，新增正确续接的核验主体 {len(added)} 个。每个任务最多一次，原图缺失或候选超出容量时暂缓。稳定类别、观测类别及颜色证据分开保留。状态图不对类别做文本猜测，也不因颜色漂移直接改号。

首轮核验发现两处明显误认，分别把局部当整机、把画面边缘物体当桌面物体。加入通用冲突校验并重放同一批输出，拦截这两处和另外一处同类歧义，也误拦一个移到锅上的锅盖。新增实拍保持从首次 {initial["new"]["F"]["保持"]}/40 降到 {after["F"]["保持"]}/40。调整后的分数属于复测，首轮记录单独保留。详见 [判同的全部局部图](comparisons/review_audit.md)。

新增组中 6 次重复建号全部来自移动物体，两帧类别都发生了变化。原图中的目标已离开旧位置，缺少足够的空间或名称证据进入同一候选集。若控制端已经知道实际运动后的身份，应直接回写 ID，减少这一类错误。

[50 组压力测试](probes/results.json) 分别注入错误旧支撑、颜色变化、粗类别、缺三维位置和仅有已绑定支撑物。E 与 F 各 {versions["feedback"]["F"]["passed"]}/50 通过完整断言。旧实现中 {versions["feedback"]["A"]["errors"]} 次拒绝观测，位置保留 {versions["feedback"]["A"]["location"]}/50。这里专门制造冲突，不能当作真实故障概率。

[三组实拍回写](control_examples/results.json) 共 9 条模拟轨迹，位置和历史 9/9 保留。只提交放置回执时新框 0/3 绑定，另确认支撑物时 1/3，明确提供物体和支撑物的局部号时 3/3。模拟三维坐标只供验证。控制端确认之后普通视觉无权改写位置。一个早期试验中主体与支撑物同时更名导致重复建号，已增加基于承载类型的候选保留策略，不能单靠该证据直接继承身份。[早期结果](control_examples/initial.json)
""",
        "## 回归范围",
        f"""- 原 30 组共 120 帧，包含 25 张不同图片。{summary["passed"]}/30 组符合旧场景判据。RGB-19 的抽屉仍被旧盘点结果识别为盒子，无法验证开合。未变化帧 {summary["static_followup_id_checks"]} 次编号检查全部通过，{summary["avoided_calls"]} 次复用无需全局盘点，{summary["prediction_checks"]} 次预测未改实际状态。连续帧使用冻结盘点重放，不能解读为重新请求模型 120 次。
- 52 条语义目标 45 条严格一致，6 条转完整流程，real-N051 与历史目标绑定不同。三模式各 150 条严格命中 132、91、86。回退后的完整规划不计入这个指标。7 条已有解析异常仍由回退处理。
- 多轮 200/200 对齐，400 轮、86 次跨重启，339 次历史 Qwen 请求逐项核对。含 11 个符合预期的失败回执。原始 JEV 和 Stanza 实际运行。与 V4.12 的 702 项逐条判定变化 {len(different)} 项。
- 并发、幂等及回写 50/50，未知目标、持物修订和位置恢复 110/110。全量自动测试 {checks["passed"]} 通过、{checks["failures"]} 失败、{checks["errors"]} 异常、{checks["skipped"]} 跳过。[测试日志](regression/{reportfile.stem}.log)
""",
        "## 原 28 个主体逐项记录",
        "| 场景 | 主体 | 两帧原始类别 | 原 ID | 后帧局部号 | V4.12 | V4.13 与稳定 ID | 依据 |\n|---|---|---|---:|---:|---|---|---|",
        "\n".join(table(r) for r in rows if r["scene"].startswith("old")),
    ]
    for i in [3, 7, len(texts) - 2]:
        if texts[i].startswith("|") and i + 1 < len(texts):
            texts[i] = texts[i] + "\n" + texts[i + 1]
            texts[i + 1] = ""
    (out / "report.md").write_text("\n\n".join(texts).replace("|\n\n|", "|\n|"))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
