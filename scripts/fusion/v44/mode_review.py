"""Compare paired observations, selection and refusal outcomes without rescoring the frozen labels."""
from collections import Counter
import json
from statistics import mean

from common import R, input_rows, read, save, sha
from module_report import save_doc, table

STORE = R / "regression/modes"
MODES = ("sim_vision", "real")


def visual_record(path, mode, case):
    number = f"{case['no']:02}"
    sample = STORE / path / mode / f"{number}.json"
    status = read(sample)
    assert sha(case) == status["case_sha"]
    source = R / status["evidence"]
    assert source == sample.with_suffix("")
    calls = read(source / "calls.json")
    assert [c["stage"] for c in calls] == status["stages"]
    profiles = {c["stage"]: c for c in calls}
    manifest = read(source / "manifest.json") if (source / "manifest.json").exists() else {}
    observed = read(source / "objects.json")
    assert observed["image_sha256"] == case["inputs"][mode]["hash"]
    assert not manifest.get("executed") and not manifest.get("dispatchable")
    objects = observed["objects"]
    by_id = {o["id"]: o for o in objects}
    selected = []
    for op in status["ops"]:
        members = []
        for key in ("item", "target"):
            if key in op:
                idx = op[key]
                members.append(f"{idx} {by_id[idx]['label']}")
        selected.append(" ".join([op["skill"], *members, op.get("relation", "")]).strip())
    boxes = [tuple(o["bbox_2d"]) for o in objects]
    duplicates = len(set(boxes)) != len(boxes)
    params = profiles.get("task_parameters")
    reason = (params or {}).get("reason")
    trace = None
    if "task_skills" in profiles:
        fp = source.parent / "preview/trace/task_skills" / (profiles["task_skills"]["request_id"] + ".json")
        payload = read(fp)
        message = json.dumps(payload["request"], sort_keys=True, ensure_ascii=False)
        trace = dict(request=sha(payload["request"]), response=sha(payload["response"]),
                     normalized=sha(message.replace(observed["observation_id"], "<observation>")),
                     trace=str(fp.relative_to(STORE)))
    return {
        "no": case["no"], "sentence": case["text"], "path": path, "mode": mode,
        "folder": str(source.relative_to(STORE)), "objects_sha": sha(objects),
        "same_box": duplicates, "question": manifest.get("question"), "full_planner": trace,
        "selected": selected, "status": status["outcome"], "errors": status["error"],
        "correct": status["correct"], "seconds": status["seconds"],
        "fast": status["fast"], "fast_attempt": params is not None,
        "fast_failure": reason, "routed": "task_router" in profiles,
        "complete": "task_skills" in profiles,
        "timing": {k: sum(t["elapsed_seconds"] for t in calls if t["stage"] == k)
                   for k in ("observation_v8", "task_router", "task_parameters", "task_skills")},
    }


def diagnostics(records):
    return {
        "total": len(records), "correct": sum(t["correct"] for t in records),
        "outcome": Counter(t["status"] for t in records),
        "bad_ready": [t["no"] for t in records if t["status"] == "ready" and not t["correct"]],
        "clarify": [t["no"] for t in records if t["status"] == "clarify"],
        "routed": sum(t["routed"] for t in records),
        "attempts": sum(t["fast_attempt"] for t in records),
        "accepted": sum(t["fast"] for t in records),
        "correct_fast": sum(t["fast"] and t["correct"] for t in records),
        "fallback": sum(t["fast_attempt"] and t["complete"] for t in records),
        "complete": sum(t["complete"] for t in records),
        "failure_reason": Counter(t["fast_failure"] for t in records if t["fast_failure"]),
        "calls_mean": {stage: mean(t["timing"][stage] for t in records)
                       for stage in records[0]["timing"]},
        "seconds_mean": mean(t["seconds"] for t in records),
    }


def build():
    paths = read(R / "model_comparison/modes_selection.json")["paths"]
    cases = input_rows("aligned")
    assert len(cases) == 30 and paths == "BF"
    allrows, timings, errors, pairs, reasons, replicas = [], [], [], [], [], []
    doc = {}
    for mode in MODES:
        records = {}
        for path in paths:
            rows = records[path] = [visual_record(path, mode, c) for c in cases]
            stats = doc[f"{path}/{mode}"] = diagnostics(rows)
            allrows.extend(rows)
            timings.append([mode, path, stats["routed"], stats["attempts"], stats["accepted"],
                            stats["correct_fast"], stats["fallback"], stats["complete"],
                            *[f"{x:.2f}" for x in stats["calls_mean"].values()], f"{stats['seconds_mean']:.2f}"])
            for reason, n in stats["failure_reason"].items():
                reasons.append([path, mode, reason, n, "、".join(str(t["no"]) for t in rows if t["fast_failure"] == reason)])
            for t in rows:
                if t["correct"]:
                    continue
                link = t["folder"]
                note = t["question"] or "、".join(t["selected"]) or t["status"]
                if t["same_box"]:
                    note += "（存在完全重合框）"
                errors.append([mode, path, t["no"], t["sentence"], t["status"], note,
                               f"[编号图]({link}/numbered.png) · [对象]({link}/objects.json) · [记录]({link}/calls.json)"])
        same = [a["objects_sha"] == b["objects_sha"] for a, b in zip(records["B"], records["F"], strict=True)]
        comparison = {}
        for label, flags in (("全部", [True] * len(same)), ("对象表逐项相同", same)):
            chunk = [(a, b) for a, b, keep in zip(records["B"], records["F"], flags, strict=True) if keep]
            outcome = Counter(("B" if a["correct"] else "") + ("F" if b["correct"] else "") for a, b in chunk)
            pairs.append([mode, label, len(chunk), outcome["BF"], outcome["B"], outcome["F"], outcome[""]])
            comparison[label] = outcome
        doc[f"pairs_{mode}"] = comparison
        paired = [(b, f) for b, f in zip(records["B"], records["F"], strict=True)
                  if b["full_planner"] and f["full_planner"]]
        aligned = [(b,f) for b,f in paired if b["full_planner"]["normalized"] == f["full_planner"]["normalized"]]
        changed = [(b,f) for b,f in aligned if b["full_planner"]["response"] != f["full_planner"]["response"]]
        detail = dict(paired=len(paired), same_except_uuid=len(aligned),
                      different_response=[b["no"] for b,_ in changed],
                      different_score=[b["no"] for b,f in changed if b["correct"] != f["correct"]])
        doc[f"planner_{mode}"] = detail
        replicas.append([mode, len(paired), len(aligned), detail["different_response"] or "无", detail["different_score"] or "无"])
    assert len(allrows) == 120
    save(STORE/"pair_details.json", dict(summary=doc, rows=allrows))
    lines = [
        "# 两条视觉路径的逐项复核",
        "同一条用户输入分别交给 V4.1（B）和五分类加 4B P7（F）。两条路径各自从原图运行第一轮视觉识别。相同来源下使用相同照片，跨模式使用不同现场。每条路在每种照片来源下共 30 次，共含 10 个基础意图，每个意图 3 种说法。",
        table("来源|范围|配对数|都通过|只有 B 通过|只有 F 通过|都未通过", pairs),
        "对象表一致要求编号、顺序、名称、包围框及状态等全部字段相同，忽略每次重新分配的观测编号。对象表发生变化时，不能把差异全部归因于第二轮规划器。纯仿真 30 条按 Scene 对象号和任务关系核对，两个版本均为 30/30。开合项目的这项分数没有进一步核对活动关节层号。",
        "## 额外调用和成本",
        table("来源|路径|首轮分类|尝试填参|快速完成|快速且正确|尝试后回退|27B 完整规划|识别秒|分类秒|填参秒|完整规划秒|总均秒",timings),
        "各阶段耗时按该行全部 30 条平均，无调用的样本在相应阶段计零。阶段计时可能重叠，整体以实测墙钟时间为准。F 的某些请求会由分类直接转入完整规划，另一些在填参失败后转入。两者分开统计。",
        table("路径|来源|填参未通过原因|次数|编号", reasons),
        "## 回退后由哪个模型选对了对象",
        table("来源|两边均调用 27B 规划|去掉观测编号后请求一致|回答有差异的编号|影响判分的编号",replicas),
        "表中只比对两边都到达完整操作规划的请求。比较时用固定占位符替换本轮观测编号，保留图像摘要、对象表、模型、提示词、采样设置与输出约束。回答按原始内容比较，包含措辞差异，不都代表技能发生变化。",
        "仿真图第 16 条 F 的 4B 因普通关系多填描述而回退，最后由 27B 选对杯子。B 和 F 在 27B 这一轮的请求去掉随机观测编号后一致。这个差异不能算作 4B 独立规划的收益。也未单独验证观测编号是否导致分歧。可核对 [B 原请求]("+next(t["full_planner"]["trace"] for t in allrows if t["mode"]=="sim_vision" and t["path"]=="B" and t["no"]==16)+") 和 [F 回退请求]("+next(t["full_planner"]["trace"] for t in allrows if t["mode"]=="sim_vision" and t["path"]=="F" and t["no"]==16)+")。",
        "## 未产生正确单任务的输出",
        table("来源|路径|编号|输入|结果|模型选择或反问|现场",errors),
        "原有判据要求获得一个明确可预览的任务。以下复核只说明实际风险，保留原判分。",
        "1. 仿真图第 16 条要求把瓶子放在杯子左边。B 已识别到杯子 1 和瓶子 2，第二轮却把桌子 3 用作位置参照。方向字段正确仍会选错参照物。可对照[图中编号](B/sim_vision/16/numbered.png)、[模型输出](B/sim_vision/16/task_skills-0.json)和[预览](B/sim_vision/16/commands.preview.json)。",
        "2. 仿真图第 22～24 条使用[同一张双层抽屉照片](B/sim_vision/22/rgb.png)。用户没有指定打开哪层，询问具体层数合理。第 22 条 B 的两个抽屉包围框完全重合，无法凭框区分层号。第 23、24 条能看到[分层编号](B/sim_vision/24/numbered.png)。这组询问与第 16 条的错误任务应分开处理。",
        "3. 真机照片第 26 条要求把抽屉推回去。B [识别到了抽屉](B/real/26/objects.json)，但缺少开合状态，[第二轮返回 unsupported](B/real/26/task_skills-0.json)。同一原图的第 25、27 条可规划。当前记录无法单独确定是状态缺失还是表达差异引起的。",
        "B 的第 18 条真机照片测试在提取对象后被外部中断，保留了未完成目录。从检查点恢复只重做没有终态的请求。耗时表使用最终完整调用，未计入中断等待。",
        "[按轮对照及阶段耗时](pair_details.json) · [主报告](../../report.md)",
    ]
    save_doc(STORE/"review.md", lines)
    for k, v in doc.items():
        if "correct" in v:
            print(k, {f:v[f] for f in ("correct","attempts","accepted","fallback","bad_ready","clarify","failure_reason")})


if __name__ == "__main__":
    build()
