"""Explain P7 quote rejections with the exact text used at inference, without changing the planner."""
from collections import Counter
import json

from common import R, read, save
from experiment import load_row
from module_report import save_doc, table


def requests_for(path, mode):
    if mode == "sim_truth":
        base = R / "full_scene" / path
        for r in read(base / "turns.json"):
            if r["trial"] != 1 or "task_parameters" not in r["stages"]:
                continue
            turn = load_row(R / r["evidence"])["turns"][r["turn"] - 1]
            calls = [q for q in turn["calls"] if q["stage"] == "task_parameters"]
            assert len(calls) == 1
            yield r["no"], r["turn"], r.get("gate_reason"), base / "trace/task_parameters" / (calls[0]["request_id"] + ".json")
    else:
        base = R / "regression/modes" / path / mode
        for r in read(base / "scores.json"):
            for q in read(R / r["evidence"] / "calls.json"):
                if q["stage"] == "task_parameters":
                    yield r["no"], 1, q.get("reason"), base / "preview/trace/task_parameters" / (q["request_id"] + ".json")


def check(path, mode):
    rows = []
    for number, turn, reason, file in requests_for(path, mode):
        record = read(file)
        user = json.loads(record["request"]["messages"][-1]["content"])
        text = user["instruction"]
        raw = record["response"]
        output = json.loads(raw) if isinstance(raw, str) else raw
        fields = {k: output[k]["mention"] for k in ("source", "destination", "target") if k in output}
        if output.get("placement"):
            fields["placement"] = output["placement"]["evidence"]
        if output.get("arm_evidence") is not None:
            fields["arm"] = output["arm_evidence"]
        wrong = [k for k, v in fields.items() if not v.strip() or v not in text]
        if reason == "evidence_not_in_input":
            assert wrong
        rows.append(dict(path=path, mode=mode, no=number, turn=turn, text=text,
                         fields=fields, wrong=wrong, reason=reason,
                         arms=user["arms"], evidence=str(file.relative_to(R))))
    return rows


def build():
    tally, raw, table_rows, examples = {}, [], [], []
    for p, mode in [("F","sim_truth"), ("H","sim_truth"), ("I","sim_truth"),
                    ("F","sim_vision"), ("F","real")]:
        calls = check(p, mode)
        raw.extend(calls)
        bad = [t for t in calls if t["reason"] == "evidence_not_in_input"]
        def group(t):
            if "arm" not in t["wrong"]:
                return "text"
            return "arm" if len(t["wrong"]) == 1 else "both"
        categories = Counter(group(t) for t in bad)
        rejected_arm = [t for t in bad if "arm" in t["wrong"]]
        solo = sum(t["arms"] == 1 for t in rejected_arm)
        reasons = Counter(k for t in bad for k in t["wrong"])
        vals = Counter(t["fields"]["arm"] for t in rejected_arm)
        extra = sum(t["reason"] == "relation_residual" and bool(t["wrong"]) for t in calls)
        tally[f"{p}/{mode}"] = dict(tasks=len(calls), rejected=len(bad), stages=categories,
              arm_tokens=vals, single_arm=solo, bad_quotes=reasons, description_also=extra)
        table_rows.append([p, mode, len(calls), len(bad), categories["arm"], categories["both"],
                           categories["text"], solo, extra])
        for area in ("arm", "both", "text"):
            t = next((r for r in bad if group(r) == area), None)
            if t:
                v = " / ".join(f"{k} = {t['fields'][k]}" for k in t["wrong"])
                examples.append([p,mode,t["no"],t["text"],v,f"[原始请求与回答](../{t['evidence']})"])
    save(R/"semantic_slots/quote_audit.json", dict(summary=tally, entries=raw))
    save_doc(R/"semantic_slots/quote_audit.md", [
        "# P7 证据字段为什么会被拒绝",
        "用每份模型请求中的 instruction 逐字核对模型引用。纯仿真取 180 组首测中的实际填参调用，两个图片分支各取 30 条中的填参调用。未进入填参的请求不计。这里只检查证据是否出现，不能从字符串匹配推断物体选择一定正确。",
        table("路径|场景|实际填参|因原文证据拒绝|仅手臂|手臂和其他|仅其他|涉及手臂且设备为单臂|先被描述拦截且证据也不符", table_rows),
        "第 5～7 列相加等于第 4 列。第 8 列是手臂两列的子集。最后一列单独统计首个错误为 relation_residual，继续查还存在引文错误的记录。它们不在第 4 列内。",
        "## 原始回答摘录",
        table("路径|场景|编号|用户原文|原句中找不到的字段|记录",examples),
        "对象目录里的名称、视觉识别时使用的语言、设备臂数与用户说过的词需要分开处理。模型可能从设备信息取出 1 或 arms:1 填到 arm_evidence，也可能把图上的中文名称当作英文原句里的名称。前一种与选择哪只手有关，后一种涉及用户指的是哪件物体。",
        "建议让模型单独标明用户是否指定了左右手，再按该字段决定是否要求手臂原文。只有一只手也可能收到对另一只手的明确要求，此时仍应检查可用性。对象引用保留编号和原文，不自动删除无法核验的证据。上述分析只读取现有请求，未改变输入、重试与原有分数。",
        "[逐条核对](quote_audit.json) · [普通关系描述字段对照](description/report.md)"])
    print(table_rows)


if __name__ == "__main__":
    build()
