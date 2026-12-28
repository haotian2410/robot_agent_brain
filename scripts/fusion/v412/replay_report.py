"""Score historical replay. A missing localization is not a correct bound ID."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay_dialogue import ROOT, durable_json, grade, load


def tally(rows):
    return dict(Counter(rows))


def measure(home, folder):
    rows = []
    for record in load(home / folder / "results.json"):
        row = record.copy()
        row["source"] = str(Path(folder) / record["id"] / "result.json")
        actual = load(home / row["source"])
        prior = actual["previous"]
        data = actual["current"]
        trace = prior["trace"]
        row["r1_accepted"] = prior["accepted"]
        row["pending_roles"] = []
        if not row["accepted"]:
            detail = (
                data.get("exit_detail")
                or prior.get("reason")
                or "requires_full_planning"
            )
            row["detail"] = detail
            if detail.startswith("routed_"):
                outcome = "other_route"
            elif detail in (
                "list index out of range",
                "parser_unavailable",
                "jev_unavailable",
            ):
                outcome = "technical"
            elif (trace.get("gate") or {}).get("lane") == "full":
                outcome = "gate"
            elif detail in (
                "ambiguous_instance",
                "near_support_unconfirmed",
                "mechanism_access_unconfirmed",
                "unresolved_mentions",
            ):
                outcome = "binding"
            elif detail == "requires_full_planning":
                outcome = "fallback"
            else:
                outcome = "slots"
        else:
            if record["mode"] != "sim_truth":
                params = data["commands"][0]["parameters"]
                roles = (
                    [("s", params["PickUp"]), ("d", params["PlaceOn"])]
                    if "PickUp" in params
                    else [("s", params)]
                )
                for key, role in roles:
                    if role.get("entity_id") is None:
                        assert role.get("target_semantics", {}).get(
                            "name"
                        ) and role.get("needs_localization")
                        row["pending_roles"].append(key)
            if row["passed"]:
                outcome = "matched"
            elif row["suite"] == "absence":
                outcome = "different_from_archive"
            elif set(row["detail"].split(", ")).issubset(row["pending_roles"]):
                outcome = "pending_localization"
                row["detail"] = "仅语义待定位 " + row["detail"]
            elif set(row["detail"].split(", ")).issubset({"s", "d"}):
                outcome = "id_unverified"
                row["detail"] = "编号未通过原图框核对 " + row["detail"]
            else:
                outcome = "parameter_mismatch"
        row["outcome"] = outcome
        if not row["accepted"] and row["mode"] != "sim_truth":
            row["detail"] = "转完整规划，" + row["detail"]
        rows.append(row)
    summary = {}
    for suite in sorted({r["suite"] for r in rows}):
        sample = [r for r in rows if r["suite"] == suite]
        summary[suite] = {
            "count": len(sample),
            "accepted": sum(r["accepted"] for r in sample),
            "strict_matched": sum(r["passed"] for r in sample),
            "r1_accepted": sum(r["r1_accepted"] for r in sample),
            "r1_strict_matched": sum(r["r1_passed"] for r in sample),
            "pending_any": sum(bool(r["pending_roles"]) for r in sample),
            "outcomes": tally(r["outcome"] for r in sample),
            "exits": tally(r["detail"] for r in sample if not r["accepted"]),
            "changed": [r["id"] for r in sample if r["r1_passed"] != r["passed"]],
        }
    return rows, summary


def dialogues(home, base):
    rows = []
    turns = []
    restarted = 0
    for f in sorted((home / "dialogue/cases").glob("*.json")):
        packet = load(f)
        before = load(base / "regression/run-06/cases" / f.name)["packet"]
        restarted += int(before["restarted"])
        row = grade(f.stem, before, packet["turns"])
        turns += packet["turns"]
        rows.append(row)
    calls = [c for t in turns for c in t["calls"]]
    return rows, {
        "count": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "turns": len(turns),
        "restarts_covered": restarted,
        "outcomes": tally(t["result"]["outcome"] for t in turns),
        "commits": sum(t["commits"] for t in turns),
        "matches": sum(c.get("exact", False) for c in calls),
        "requests": len(calls),
        "calls": tally(c.get("stage", "unexpected") for c in calls),
        "no_generation_turns": sum(not t["calls"] for t in turns),
    }


def run(home, base):
    latest = (
        "confirmed/single"
        if (home / "confirmed/single/results.json").exists()
        else "single"
    )
    a, summary = measure(home, latest)
    b, ds = dialogues(home, base)
    assert len(a) == 502 and len(b) == 200
    summary["dialogue"] = ds
    for folder in ("single-first", "single-second", "single"):
        if folder == latest:
            continue
        if (home / folder / "results.json").exists():
            records, metrics = measure(home, folder)
            durable_json(
                home / (folder + ".json"), {"metrics": metrics, "cases": records}
            )
    summary["notes"] = [
        "独立 SQLite 与临时场景。零控制下发。真实 JEV、Stanza、R1 快路和 V4.12 视觉图快路。纯仿真只复用 R1，不创建图。",
        "原始图哈希与历史观测逐张核对。V4.5 视觉观测重放，不重新调用 VLM。控制空手为模拟回执。",
        "单 Task 为快路验收，未受理表示请求转完整规划或其他路径。未生成完整流程答案。待定位不算已绑定，图框评分未通过也不直接判为机器人错抓。",
        "原 52 缺失目标以历史 task.review.json 的待定位角色、名字、绑定和关系为参照，未找到语义目标不是定位失败。",
        "200 组采用 HTTP 服务复跑并重启。Qwen 复用原请求实录，逐次比对输入完全一致，仅验证冻结输出下的行为，无新大模型准确率结论。",
        "ms 为本地回放耗时，视觉帧及大模型响应均来自历史档案。相同模式的 A/B 对照共用原句解析，不作线上速度对比。",
        "single-first 保存未传视觉别名与旧 near 评分版本，single-second 保存补传别名及区分参照物和支撑面后的阶段结果。single 保存目的地约束修复前的快路结果。",
        f"最终快路统计来自 {latest}。",
    ]
    durable_json(home / "cases.json", a + b)
    durable_json(home / "summary.json", summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument(
        "--base", type=Path, default=ROOT / "var/integration-r1/20261228-0047"
    )
    args = p.parse_args()
    run(args.out, args.base)
