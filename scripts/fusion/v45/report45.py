"""Build review notes and checks from frozen first responses, without re-inference."""

import html
import json
import re

from benchmark45 import getgate
from ledger45 import HEAD, MODE, MODEL, write
from score45 import CASES, PT, statistics
from shared45 import HEADS, MODELS, MODES, R, digest, read, rows, save


def paired():
    matched = {}
    for mode in ("sim_truth", "real"):
        stats = {}
        for h in HEADS:
            outcomes = {}
            for split in ("eval", "negative"):
                data = []
                for c in rows(split):
                    g = getgate(split, c, mode)[h]
                    # Raising the .12 threshold to .20 can only remove authorizations.
                    a = g["authorized"] if g["margin"] >= 0.20 else "standard"
                    data.append((a == c["task"], a != "standard"))
                outcomes[split] = {
                    "correct": sum(x[0] for x in data),
                    "passed": sum(x[1] for x in data),
                }
            stats[h] = outcomes
        matched[mode] = stats
    return matched


def point_cards(jobs):
    body = [
        """<!DOCTYPE html><html lang="zh"><meta charset="utf-8"><title>V4.5 | 二维选点核对</title>
<style>body{font:16px/1.6 system-ui;margin:3vw;color:#153445;background:#f3f7f8}section{display:grid;grid-template-columns:repeat(auto-fit,minmax(365px,1fr));gap:18px}article{background:white;border-radius:14px;padding:16px}img{width:100%;display:block;aspect-ratio:4/3;object-fit:contain}small{color:#355a78}a{color:#006658}summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>
<h1>候选点与原始观测</h1><p>按指令编号排序。有效点显示叠加图，未通过时显示编号图。目标区按外部标注独立计分，只核对中心位置。独立诊断没有绑定，不计入快速链路。</p><section>"""
    ]
    for tag, j in sorted(
        jobs.items(), key=lambda pair: (pair[1]["id"], pair[1]["mode"])
    ):
        path = "jobs/" + tag + "/"
        img = "placements.png" if j["valid"] else "numbered.png"
        label = "独立诊断" if j["diagnostic"] else "固定绑定"
        grade = (
            "协议拒绝"
            if not j["valid"]
            else (
                "落入标注区"
                if j["hit"]
                else "位置未命中"
                if j["region"]
                else "协议通过"
            )
        )
        body.append(
            f"""<article><small>{j["id"]} · {MODE[j["mode"]]} · {label}</small><h3>{html.escape(CASES[j["id"]]["text"])}</h3><a href="{path}{img}"><img loading="lazy" src="{path}{img}"></a><p>{grade}　{j["point"] or ""}</p><a href="{path}manifest.json">任务证据</a>　<a href="{path}objects.json">对象表</a>　<a href="{path}call-0.json">首轮响应</a><details><summary>参数及诊断</summary><pre>{html.escape(json.dumps(j, ensure_ascii=False, indent=2))}</pre></details></article>"""
        )
    (PT / "review.html").write_text("\n".join(body) + "</section></html>")


def report(stats, rs, jobs):
    stats["same_margin_020"] = paired()
    stats["time_scope"] = (
        "Semantic component only. Paired scores before point selection. Qualified adds protocol and annotated position where required."
    )
    stats["storage"] = read(R / "storage_audit.json")[-1]
    stats["model_load_log_ms"] = {}
    for path in sorted((R / "logs").glob("serve-*.log")):
        found = re.search(
            r"(?m)^(\d+)\.(\d+)\.(\d+)\.(\d+).*?model loaded", path.read_text()
        )
        if found:
            hours, sec, ms, us = map(int, found.groups())
            stats["model_load_log_ms"].setdefault(path.name.split("-")[1], []).append(
                hours * 60000 + sec * 1000 + ms + us / 1000
            )
    stats["by_category"] = []
    for m in MODES:
        for mdl in MODELS:
            sub = [
                r
                for r in rs
                if r["head"] == "single"
                and r["mode"] == m
                and r["model"] == mdl
                and r["split"] == "eval"
            ]
            for cat in dict.fromkeys(r["category"] for r in sub):
                group = [r for r in sub if r["category"] == cat]
                stats["by_category"].append(
                    {
                        "mode": m,
                        "model": mdl,
                        "category": cat,
                        "n": len(group),
                        "accepted": sum(x["accepted"] for x in group),
                        "correct": sum(x["correct"] for x in group),
                        "qualified": sum(x["qualified"] for x in group),
                    }
                )
    save(R / "report.json", stats)
    point_cards(jobs)
    cov = stats["coverage"]
    full = [x for x in cov if x["head"] != "oracle"]

    def table(items):
        return "\n".join("| " + " | ".join(map(str, fields)) + " |" for fields in items)

    first = table(
        [
            [
                MODE[c["mode"]],
                HEAD[c["head"]],
                MODEL[c["model"]],
                c["accepted"],
                c["correct"],
                c["wrong"],
                f"{c['precision']:.1%}",
                f"{c['effective']:.1%}",
                c["qualified"],
                c["negatives"]["accepted"],
            ]
            for c in full
        ]
    )
    ordinary = table(
        [
            [
                MODE[c["mode"]],
                MODEL[c["model"]],
                f"{c['ordinary']['correct']}/{c['ordinary']['accepted']}",
                c["special"]["correct"],
                c["eligible_points"],
                c["special"]["qualified"],
                c["correct"] - c["special"]["correct"] - c["ordinary"]["correct"],
            ]
            for c in full
            if c["head"] == "single"
        ]
    )
    oracle = table(
        [
            [
                MODE[c["mode"]],
                MODEL[c["model"]],
                c["correct"],
                c["accepted"],
                f"{c['precision']:.1%}",
                f"{c['effective']:.1%}",
            ]
            for c in cov
            if c["head"] == "oracle"
        ]
    )
    times = table(
        [
            [
                MODEL[m],
                round(t["first_ms"], 1),
                t["warm"]["mean"],
                t["warm"]["p50"],
                t["warm"]["p95"],
                t["jev"]["p50"],
                t["parse"].get("p50", "—"),
                t["fill"]["p50"],
                f"{t['stable']}/42",
            ]
            for m, t in stats["performance"].items()
        ]
    )
    windows = table(
        [
            [
                MODE[t["mode"]],
                "独立诊断" if t["diagnostic"] else "固定绑定",
                t["cases"],
                t["jobs"],
                t["raw"],
                t["valid"],
                t["hits"],
            ]
            for t in stats["points"]
        ]
    )
    # Attach manually reviewed image findings only to their exact measured run.
    annotations = R / "baselines/review.json"
    review = read(annotations) if annotations.exists() else {}
    if review.get("metrics") == digest(
        {k: v for k, v in stats.items() if k not in ("storage", "model_load_log_ms")}
    ):
        md = review["template"].format(
            first=first, ordinary=ordinary, oracle=oracle, times=times, windows=windows
        )
    else:
        md = (
            "# Brain 单 Task 实验\n\n本次结果尚未经人工看图核验。请查阅 [分项汇总](report.json)。\n\n|模式|分类头|填参器|受理|参数正确|误收|受理正确率|有效命中率|预览通过|负例误收|\n|---|---|---|---:|---:|---:|---:|---:|---:|---:|\n"
            + first
            + "\n"
        )
    (R / "report.md").write_text(md)


if __name__ == "__main__":
    s, rs, jobs = statistics()
    write(s, rs, jobs)
    report(s, rs, jobs)
