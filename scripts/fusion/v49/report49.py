"""Publish an auditable Markdown view of score49 and the paired fast-lane checks."""

import json
import os
from collections import Counter
from pathlib import Path

from paths46 import read, save

W = Path(os.environ["W"])


def text(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def percentage(n, total):
    return f"{n}/{total}（{n / total:.1%}）"


def brief(turn):
    return turn["status"] + (
        " #" + ",".join(map(str, turn["ids"])) if turn["ids"] else ""
    )


def outcome(r):
    arm = r["v49"]
    return (
        "直接通过"
        if arm["first"]
        else "两轮内纠正"
        if arm["correct"]
        else "补充后通过"
        if arm["strict_after"]
        else "未通过"
    )


def detail(r):
    row = r["v49"]
    turns = list(row["turns"])
    messages = list(r["steps"])
    if row["extra"]:
        turns.append(row["extra"])
        messages.append(row["follow"]["answer"])
    lines = [f"### [{r['id']}](raw/{row['proof']}) · {outcome(r)}", ""]
    for n, (req, t) in enumerate(zip(messages, turns, strict=True), 1):
        role = (t["projection"] or {}).get("decision") or t["lane"]
        link = " ".join(
            f"[{step}](raw/{trace})"
            for step, trace in zip(t["stages"], t["traces"], strict=True)
        )
        lines.append(
            f"{n}. {text(req)}　**{brief(t)}**　{role}　{round(t['ms'])} ms　{link}"
        )
        if t["reply"] and not t["commits"]:
            lines.append("   > " + text(t["reply"]))
    if not row["strict_after"]:
        lines.append(
            "\n未通过项为" + "、".join((row["supplement"] or row["grade"])["errors"])
        )
    return lines + [""]


def main():
    folder = W / "evaluation/full"
    rows = read(folder / "records.json")
    s = read(folder / "summary.json")
    fast = read(W / "fastreg/summary.json")
    assert (
        len(rows) == s["n"] == 200
        and s["priority"]["n"] == 15
        and fast["total_pairs"] == 950
    )
    pilot = read(W / "evaluation/priority/records.json")
    assert {x["id"]: x["v49"] for x in pilot} == {
        x["id"]: x["v49"] for x in rows if x["priority"]
    }
    for path, subset in [
        ("priority", [x for x in rows if x["priority"]]),
        ("failed", [x for x in rows if not x["v49"]["strict_after"]]),
        ("cases", rows),
    ]:
        lines = [
            f"# V4.9 逐组核验 · {len(subset)} 组",
            "",
            "每组编号链接到场景和执行回执。第三句为收到系统追问后的预设模拟回答。井号后的数字为实际发生变化的实例编号。",
            "",
        ]
        for r in subset:
            lines += detail(r)
        (W / (path + ".md")).write_text("\n".join(lines) + "\n")
    turns = [
        t
        for r in rows
        for t in r["v49"]["turns"] + ([r["v49"]["extra"]] if r["v49"]["extra"] else [])
    ]
    assert all(t["cd_calls"] <= 1 for t in turns)
    s["calls"] = dict(Counter(t["cd_calls"] for t in turns))
    s["decisions"] = dict(
        Counter((t["projection"] or {}).get("decision") or t["lane"] for t in turns)
    )
    s["generative_calls"] = dict(
        Counter(stage for turn in turns for stage in turn["stages"])
    )
    s["cd_only_commits"] = sum(
        t["commits"] for t in turns if t["stages"] == ["context_decomposition"]
    )
    log = W / "logs/metered.jsonl"
    if log.exists():
        records = [json.loads(line) for line in log.read_text().splitlines()]
        s["transport"] = {
            "status": dict(Counter(r["status"] for r in records)),
            "port": dict(Counter(r["port"] for r in records)),
            "client_count": len(records),
        }
    s["fast"] = fast
    s["runtime_scope"] = "sim_truth / temporary sessions / no controller dispatch"
    save(W / "report.json", s)
    final = s["strict_after"]
    quick = s["priority"]
    a = s["v48_overlap"]

    def result(v, key):
        return percentage(
            v["strict_after"]["total"] if key == "after" else v["v49"][key], v["n"]
        )

    body = [
        "# V4.9 纯仿真多轮上下文与快路回归",
        "",
        "先复测 V4.8 仍未通过的 15 组，再完成其余 185 组。同一批记录合并评分，没有将定向样本额外加权。所有编辑都在临时场景内完成，未下发控制动作。",
        "",
        "|样本|首次通过|原两轮内通过|含一次用户补充|",
        "|---|---:|---:|---:|",
        f"|上版未通过的 15 组|{result(quick, 'first')}|{result(quick, 'final')}|{result(quick, 'after')}|",
        f"|全量 200 组|{result(s, 'first')}|{result(s, 'final')}|{result(s, 'after')}|",
        f"|V4.7 同批存档|{percentage(s['v47']['first'], 200)}|{percentage(s['v47']['final'], 200)}|未做同口径第三轮|",
        "",
        f"首次通过要求两轮均正确且无模型重试、引用修复。原两轮内通过允许 U 纠错和引用修复。系统提出澄清且第二轮未修改场景时才允许使用事前冻结的答句。共 {s['answers']['n']} 组追加了用户轮次，其中 {len(s['answers']['recovered'])} 组由此通过。正确拒绝、正确取消、现场仍缺物时的重新核查计为正确处理，不计为编辑成功。",
        "",
        f"V4.8 只有 {a['n']} 组可逐组对照。原两轮通过从 {a['v48_two']} 组变为 {a['v49_two']} 组。允许一次补充后从 {a['v48_after']} 组变为 {a['v49_after']} 组。曾通过而本轮未通过的组为 {'、'.join(a['lost']) or '无'}。",
        "",
        f"对照 V4.7，原两轮新增通过 {len(s['correct']['gained'])} 组，原通过转未通过 {len(s['correct']['lost'])} 组。补充后仍未通过的组为 {'、'.join(final['failed']) or '无'}。",
        "",
        "## 执行核验",
        "",
        f"共检查 {len(turns)} 个用户轮次，其中 {s['calls'].get(1, 0)} 轮调用一次 C+D，其余跳过。每轮都复核重复请求及回执，包含 {s['restarts']} 组会话重启。需要重新理解的新编辑仍可调用 U。失败轮有提交的组为 {'、'.join(s['v49']['published_on_failed_turn']) or '无'}。",
        "",
        "|快路|样本|V4.7 受理|V4.9 受理|受理与结果一致|",
        "|---|---:|---:|---:|",
    ]
    for b, title in (("edits", "编辑"), ("robot", "机器人"), ("probes", "路由边界")):
        c = fast["counts"][b]
        body.append(
            f"|{title}|{c['n']}|{c['v47_accepted']}|{c['v49_accepted']}|{c['signature_matches']}|"
        )
    body += [
        "",
        f"快路测试禁止生成调用。与 V4.8 的 110 条重叠样本有 {fast['subset_changes']} 条差异。结果一致只能说明行为未变，其中机器人按原参数标准正确命中 {fast['counts']['robot']['v49_hit']} 条，已受理但未通过的任务见快路明细。",
        "",
        "## 重试与回退",
        "",
        f"原两轮内有 {s['v49']['retry_groups']} 组发生生成阶段重试，{s['v49']['local_repair']} 组使用引用修复。每条用户输入都单独核对了 C+D 的调用次数。{s['cd_only_commits']} 轮在仅调用 C+D 后完成提交，未另外调用生成式 U。",
        "",
        "|多轮场景组|总数|V4.7 原两轮|本轮原两轮|本轮含一次补充|",
        "|---|---:|---:|---:|---:|",
    ]
    for key, v in s["breakdown"].items():
        body.append(
            f"|{key}|{v['n']}|{v['v47']['final']}|{v['v49']['final']}|{v['strict_after']['total']}|"
        )
    body += [
        "",
        "## 耗时",
        "",
        "|原两轮任务|平均秒数|中位秒数|P95 秒数|",
        "|---|---:|---:|---:|",
    ]
    for version, title in (("v47", "V4.7 同题存档"), ("v49", "V4.9 本轮")):
        stats = s[version]["pair_ms"]
        body.append(
            "|"
            + title
            + "|"
            + "|".join(f"{stats[key] / 1000:.2f}" for key in ["mean", "p50", "p95"])
            + "|"
        )
    body += [
        "",
        "数据为测试进程内两轮计时之和，不含额外用户回答。不同并发、缓存和机器负载下不能据此推断线上提速。预试共享 27B 时曾因上下文缓存不足中断。独立 CPU 检查期间发现额外授权边界，补了反向验证。两批中断记录都保存在 interrupted 目录，均未计入正式成绩。",
        "",
        "[15 组逐条复测](priority.md) · [剩余未通过](failed.md) · [全部对话及回执](cases.md) · [评分明细](evaluation/full/records.json) · [快路记录](fastreg/summary.json) · [预设补充](extension/replies49.md) · [统计](report.json)",
    ]
    if "transport" in s:
        body += [
            "",
            f"正式复测在本地串行发送 27B 请求，按空闲状态限流，记录到 {s['transport']['client_count']} 次模型请求。计时包含等待，见[传输记录](logs/metered.jsonl)。",
        ]
    (W / "report.md").write_text("\n".join(body) + "\n")


if __name__ == "__main__":
    main()
