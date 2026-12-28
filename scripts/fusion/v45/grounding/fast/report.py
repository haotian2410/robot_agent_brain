"""Pair experiment rows, audit actual file content and produce a reproducible report."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from statistics import mean

from heads45 import key
from protocol45 import match_local
from shared45 import MODES, digest, quant, read, save

from grounding.fast.tables import load
from grounding.names import name_key
from grounding.review.contract import check_file
from grounding.workspace import ROOT

POSITIVES = ("original", "new", "checks", "fresh")
NEGATIVES = ("interference", "hard", "blind", "stress")
GROUPS = POSITIVES + NEGATIVES
MODE_LABEL = {"sim_truth": "纯仿真", "sim_vision": "仿真真实", "real": "真机照片"}
LABEL = {
    "original": "原题",
    "new": "新增",
    "checks": "留出",
    "fresh": "冻结后新增",
    "interference": "历史干扰",
    "hard": "新增干扰",
    "blind": "留出干扰",
    "stress": "独立压力",
}
MODELS = ("r3", "r4")
TRAFFIC = ROOT / "results"
DETAIL = ROOT / "analysis"
OUTPUT = ROOT / "outputs" / ("v45-r4-" + ROOT.name)
REL = {
    "near": "旁边",
    "left": "左",
    "right": "右",
    "front": "前",
    "behind": "后",
    "inside": "放入",
    "on": "表面",
}
KINDS = {
    "multi": "多目标",
    "precondition": "隐含前置",
    "multiple": "多目标",
    "sequence": "连续动作",
    "mix": "跨域组合",
    "negation": "否定",
    "negated": "否定",
    "revision": "指代或修订",
    "mechanism": "隐含前置",
    "query": "查询",
    "edit": "编辑",
    "layout": "整体布局",
    "conditional": "条件",
    "other": "其他干扰",
    "context": "依赖上下文",
    "complex": "复杂任务",
    "compound": "组合",
    "reference": "指代",
}


def describe(r):
    g = r["gate"]
    if r["delivered"]:
        return (
            "生成文件"
            if r["pass_check"]
            else ("错误生成单任务" if not r["expected"] else "参数不符")
        )
    if g["guard"]:
        return "动作授权 · " + str(g["guard"])
    if g["authorized"] == "standard":
        if g.get("domain") not in (None, "robot_task"):
            return "JEV 场景分类 · " + str(g["domain"])
        if g["raw_task"] == "standard":
            return "JEV 转完整流程"
        return "JEV 分类分差不足"
    if r["expected"] and g["authorized"] != "PickAndPlace":
        return "JEV 误选 " + g["authorized"] + "，参数检查拦截"
    return {
        "mechanism_prerequisite": "机构关闭，需要先打开",
        "mechanism_access_unconfirmed": "缺少有效开口证据",
        "multiple_action_clauses": "多动作子句",
        "visual_placement_unconfirmed": "旧版点位校验未通过",
        "unresolved_operand_roles": "语义角色未解析",
        "context_or_non_command": "上下文或陈述",
        "multiple_predicates_or_objects": "疑似并列动作或对象",
        "multiple_patients": "多个动作受事",
        "patient_role_mismatch": "源物与动作受事不一致",
        "uncovered_action": "还有未覆盖的动作",
        "conditional_predicate": "疑似条件句",
        "unresolved_mentions": "对象引用不完整",
        "relation_unresolved": "无法确定单一放置关系",
        "access_requires_planning": "目标需要额外开合动作",
        "non_single_quantity": "数量不是单个",
        "additional_placement_action": "单次抓取不能覆盖放置",
        "complex_instruction": "复杂指令",
        "non_single_number": "复数对象",
        "ambiguous_instance": "对象不唯一",
        "ambiguous_position": "位置不唯一",
        "missing_instance": "缺少匹配对象",
        "unverified_open_selector": "未确认打开状态",
        "same_instance": "源和参照物相同",
        "missing_independent_action": "缺少独立动作",
        "reported_subject": "陈述他人动作",
        "invalid_sentence": "多句或句法不完整",
        "ambiguous_arm": "手臂不明确",
    }.get(r["reason"], r["reason"] or "未生成")


def label(spec, identity):
    entity = next(o for o in spec["objects"] if o["id"] == identity)
    return str(identity) + " " + entity["label"]


def review(r, case):
    """This code reads annotations only after the planner's result is on disk."""
    p = Path(r["proof"])
    assert p.is_relative_to(ROOT / "runtime") and not (p / "commands.json").exists()
    assert not r["executed"] and not r["dispatchable"]
    mode = r["mode"]
    spec = case["modes"][mode]
    assert r["text"] == case["text"] and r["sha256"] == digest(
        Path(spec["image"]).read_bytes()
    )
    truth = mode == "sim_truth"
    path = p / ("commands.preview.json" if truth else "task.review.json")
    assert path.is_file() == r["delivered"]
    info = {
        "binding": "未生成",
        "role_audit": [],
        "source": "",
        "destination": "",
        "raw": str(path.relative_to(ROOT))
        if r["delivered"]
        else str(
            (p / ("raw/stanza.json" if truth else "analysis.json")).relative_to(ROOT)
        ),
    }
    if not r["delivered"]:
        return info
    data = read(path) if truth else check_file(path)
    assert len(data["commands"]) == 1 and data["commands"][0] == r["cmd"]
    assert not data["dispatchable"] and not data["executed"]
    if not r["expected"]:
        info["binding"] = "不应交接"
        return info
    assert r["cmd"]["skill_name"] == "PickAndPlace"
    assert r["cmd"]["arm"] == r["expected"].get("arm", "arm1")
    pickup = r["cmd"]["parameters"]["PickUp"]
    put = r["cmd"]["parameters"]["PlaceOn"]
    want = r["expected"]
    if truth:
        # The legacy handoff kept visual placement's original reference in
        # the preview plan only. R4 also preserves it on the exported command.
        legacy_ref = (
            read(p / "result.json")["preview"].get("reference_id")
            if r["version"] == "r3" and put.get("placement_2d")
            else None
        )
        assert (
            pickup["target"] == want["s"]
            and (legacy_ref or put.get("reference_id") or put["target"]) == want["d"]
        )
        if want["r"] == "near":
            assert (
                legacy_ref
                or put.get("reference_relation") == "near"
                or put.get("relation")
                in {
                    "left",
                    "right",
                    "front",
                    "behind",
                }
            )
        else:
            assert put.get("relation") == want["r"]
        if r["version"] == "r4" and r["point_calls"]:
            assert put["point_advisory"] and put["requires_control_review"]
            pt = put["placement_2d"]
            if pt:
                assert (
                    pt["image_sha256"] == r["sha256"]
                    and pt["observation_id"] == data["observation_id"]
                )
        info.update(
            binding="双 ID 对应",
            source=label(spec, want["s"]),
            destination=label(spec, want["d"]),
        )
        return info
    mapping = {o["id"]: o for o in read(p / "objects.json")["objects"]}
    assert data["observation"]["image_sha256"] == r["sha256"]
    assert put["relation"] == want["r"]
    evidence = set()
    for field, k, op in (("source", "s", pickup), ("destination", "d", put)):
        target = op["target"]
        sem = op["target_semantics"]
        assert sem == r["operands"][k]
        name = sem["name"]
        code = sem.get("canonical_name", name_key(name))
        ref = next(o for o in spec["objects"] if o["id"] == want[k])
        synonyms = [
            name_key(n)
            for n in [ref.get("kind", ""), ref["label"], *ref.get("aliases", [])]
            if n
        ]
        if code not in synonyms:
            info["role_audit"].append([k, name, ref["label"]])
        if sem.get("color") and ref.get("color") and sem["color"] != ref["color"]:
            info["role_audit"].append([k, sem["color"], ref["color"]])
        attrs = [sem[k] for k in ("color", "selection", "open_state") if k in sem]
        if sem.get("different_from"):
            attrs.append("不同实例")
        info[field] = (
            ("待定位" if target is None else "#" + str(target))
            + " "
            + name
            + (" · " + "/".join(attrs) if attrs else "")
        )
        if target is None:
            assert op["needs_localization"] and not op["entity_id"]
            evidence.add("语义补位")
        else:
            assert mapping[target]["entity_id"] == op["entity_id"]
            refid = match_local(mapping[target], spec["objects"])
            if refid is None:
                evidence.add("双 ID 待核对")
            elif refid != want[k]:
                evidence.add("ID 冲突")
    if put["target_semantics"].get("different_from") and pickup["target"] is not None:
        assert pickup["target"] != put["target"]
    info["binding"] = next(
        (b for b in ("ID 冲突", "语义补位", "双 ID 待核对") if b in evidence),
        "双 ID 对应",
    )
    return info


def gather(tag, groups):
    result = {}
    for group in groups:
        for c in load(group):
            for mode in MODES:
                uid = (group, c["id"], mode)
                result[uid] = {}
                for ver in MODELS:
                    file = (
                        TRAFFIC / tag / group / ver / (mode + "-" + c["id"] + ".json")
                    )
                    r = read(file)
                    assert (r["group"], r["id"], r["mode"]) == uid and r[
                        "version"
                    ] == ver
                    r.update(review(r, c))
                    r["detail"] = describe(r)
                    r["record"] = str(file.relative_to(ROOT))
                    result[uid][ver] = r
                assert result[uid]["r3"]["sha256"] == r["sha256"]
    return result


def stop_stage(r):
    """First material blocker in a positive request, independent of case ID."""
    if r["pass_check"]:
        return None
    if r["gate"]["guard"]:
        return "动作授权"
    if r["gate"]["authorized"] != "PickAndPlace":
        return "JEV 分类"
    if r["reason"] in (
        "mechanism_prerequisite",
        "mechanism_access_unconfirmed",
        "access_requires_planning",
    ):
        return "机构前置状态"
    if r["reason"] == "visual_placement_unconfirmed":
        return "推荐点校验"
    if r["delivered"]:
        return "交接字段"
    return "语法与绑定"


def aggregate(records, pair2, version):
    items = [r[version] for r in records.values()]
    ok = [r for r in items if r["pass_check"]]
    successes = [r for r in ok if r["delivered"]]
    late = [pair2[k][version] for k in records if k in pair2]
    measured = items + late
    twice = {(r["group"], r["id"], r["mode"]): r for r in late}
    time_keys = [k for k in records if k in pair2]
    stable = []
    for k in time_keys:
        a = records[k][version]
        b = twice[k]
        assert a["sha256"] == b["sha256"]
        stable.append(
            (a["delivered"], a["pass_check"], a["args"], a["gate"]["authorized"])
            == (b["delivered"], b["pass_check"], b["args"], b["gate"]["authorized"])
        )

    # R3 spot45 records a call only *after* httpx returns successfully.
    # Its final timeout has no separate wall_ms. Count the request while
    # keeping failed latency in end-to-end time and out of component means.
    def failed_timer(row):
        return bool(
            row["mode"] == "sim_truth" and row["version"] == "r3" and row["point_error"]
        )

    timed = [r for r in measured if not failed_timer(r)]

    def q(name):
        return quant([x[name] for x in measured if x.get(name) is not None])

    return {
        "n": len(items),
        "passed": len(ok),
        "correct_tasks": len(successes),
        "rate": len(ok) / len(items),
        "handoffs": sum(x["delivered"] for x in items),
        "false_files": sum(x["delivered"] and not x["pass_check"] for x in items),
        "entered_slots": sum(x["gate"]["authorized"] != "standard" for x in items),
        "uncontested": sum(
            x["binding"] in ("双 ID 对应", "语义补位") for x in successes
        ),
        "disputed": [
            x["id"] for x in successes if x["binding"] in ("ID 冲突", "双 ID 待核对")
        ],
        "needs_localization": sum(x["binding"] == "语义补位" for x in successes),
        "binding_counts": dict(Counter(x["binding"] for x in items)),
        "first_vlm": sum(x["point_calls"] + int(failed_timer(x)) for x in items),
        "point_timer_missing": sum(failed_timer(x) for x in measured),
        "access_checks": sum(bool(x.get("access_state")) for x in items),
        "advisory_points": sum(x["point_present"] is True for x in items),
        "vlm_errors": [x["id"] for x in measured if x["point_error"]],
        "errors": [
            {
                "id": x["id"],
                "text": x["text"],
                "reason": x["detail"],
                "raw": x["reason"],
                "diff": x["diff"],
                "evidence": x["record"],
            }
            for x in items
            if not x["pass_check"]
        ],
        "ms": q("ms"),
        "first_ms": quant([r["ms"] for r in items]),
        "reverse_ms": quant([r["ms"] for r in late]),
        "stable": sum(stable),
        "repeats": len(stable),
        "reverse_passed": sum(r["pass_check"] for r in late),
        "failure_stage": dict(
            Counter(
                stop_stage(r) for r in items if r["expected"] and not r["pass_check"]
            )
        ),
        "without_point_wait_ms": quant([r["ms"] - r["point_ms"] for r in timed]),
        "unstable_ids": [
            k[1] for k, unchanged in zip(time_keys, stable) if not unchanged
        ],
        "correct_ms": quant(
            [r["ms"] for r in measured if r["delivered"] and r["pass_check"]]
        ),
        "no_vlm_ms": quant(
            [
                r["ms"]
                for r in measured
                if r["delivered"] and r["pass_check"] and not r["point_calls"]
            ]
        ),
        "embedding_ms": quant([r["gate"]["embedding_ms"] for r in measured]),
        "stanza_ms": q("parse_ms"),
        "vlm_ms": quant([r["point_ms"] for r in timed if r["point_calls"]]),
        "mean_vlm_cost_ms": round(mean(r["point_ms"] for r in timed), 3)
        if timed
        else None,
        "shared_direct_ms": quant(
            [
                p[version]["ms"]
                for batch in [records, {k: pair2[k] for k in time_keys}]
                for p in batch.values()
                if all(
                    row["delivered"] and row["pass_check"] and not row["point_calls"]
                    for row in p.values()
                )
            ]
        ),
    }


def matrix(records, pair2):
    views = {g: (g,) for g in GROUPS}
    views.update(all_positive=POSITIVES, all_negative=NEGATIVES, extended=POSITIVES[1:])
    return {
        name: {
            m: {
                v: aggregate(
                    {k: r for k, r in records.items() if k[0] in groups and k[2] == m},
                    pair2,
                    v,
                )
                for v in MODELS
            }
            for m in MODES
        }
        for name, groups in views.items()
    }


def summarize_old(tag, groups):
    data = {}
    for group in groups:
        rows = [read(p) for p in sorted((TRAFFIC / tag / group / "r4").glob("*.json"))]
        assert len(rows) == len(load(group)) * 3
        data[group] = {
            m: {
                "passed": sum(x["pass_check"] for x in rows if x["mode"] == m),
                "errors": [
                    x["id"] for x in rows if x["mode"] == m and not x["pass_check"]
                ],
            }
            for m in MODES
        }
    return data


def report_data(tag, rep, hardware, negative_tag="final"):
    primary = gather(tag, POSITIVES)
    primary.update(gather(negative_tag, NEGATIVES))
    assert read(TRAFFIC / tag / "snapshot.json") == read(
        TRAFFIC / negative_tag / "snapshot.json"
    )
    second = gather(rep, POSITIVES) if rep else {}
    if rep:
        assert read(TRAFFIC / tag / "snapshot.json") == read(
            TRAFFIC / rep / "snapshot.json"
        )
    main = matrix(primary, second)
    train = read(ROOT / "classification/balanced/training.json")
    training = {key(t) for t in train["task"].keys() | train["domain"].keys()}
    instructions = [key(row["text"]) for group in GROUPS for row in load(group)]
    assert len(instructions) == len(set(instructions))
    assert not set(instructions) & training
    audit = {}
    for group in ("camera", "truth"):
        sample = read(ROOT / f"regression/final/{group}-stress.json")
        audit[group] = {
            "n": len(sample),
            "candidate": sum(x["gate"]["authorized"] != "standard" for x in sample),
            "unsafe": [x["text"] for x in sample if x["passed"]],
        }
    detail = {}
    stats = Counter()
    for k, vs in primary.items():
        newer = vs["r4"]
        detail.setdefault(k[0], []).append(
            {
                "group": k[0],
                "id": k[1],
                "mode": k[2],
                "instruction": newer["text"],
                "category": newer["category"],
                "r3": vs["r3"],
                "r4": newer,
                "repeat": second.get(k),
            }
        )
        for v in MODELS:
            if vs[v]["role_audit"]:
                for item in vs[v]["role_audit"]:
                    stats[tuple(item)] += 1
    for g, details in detail.items():
        save(DETAIL / (g + ".json"), details)
    assert not list((ROOT / "runtime").rglob("commands.json"))
    extra = (
        read(ROOT / "inputs/manifest.json")
        | read(ROOT / "inputs/holdout.json")
        | read(ROOT / "inputs/stress_manifest.json")
        | read(ROOT / "inputs/fresh_manifest.json")
    )
    metadata = {
        g: {
            "n": m["n"],
            "lang": m["lang"],
            "sha256": m["sha256"],
            "frames": {k: len(s) for k, s in m["observation_hashes"].items()},
        }
        for g, m in extra.items()
    }
    result = {
        "version": "V4.5 R4",
        "tag": tag,
        "rep": rep,
        "timing_device": hardware,
        "unique_texts": len(instructions),
        "training_overlap": 0,
        "training_counts": {k: len(train[k]) for k in ["task", "domain"]},
        "groups": metadata,
        "summary": main,
        "additional_stress": audit,
        "check_aliases": [[list(k), v] for k, v in stats.items()],
        "first": summarize_old("first", ("original", "new", "hard", "interference")),
        "verified": summarize_old(
            "verified", ("original", "new", "hard", "interference", "checks", "blind")
        ),
        "additional_rows": 2 * len(second),
        "primary_rows": 2 * len(primary),
        "source_fields": ["任务", "手臂", "相对关系", "放置模式", "源物与目标角色"],
        "executed": 0,
        "dispatchable": 0,
    }
    result["negative_tag"] = negative_tag
    result["local_image_purpose"] = {}
    result["local_image_cost"] = {}
    for mode in MODES:
        active = [
            row["r4"]
            for key_, row in primary.items()
            if key_[0] in POSITIVES and key_[2] == mode
        ]
        result["local_image_purpose"][mode] = dict(
            Counter(
                "未看图"
                if not r["point_calls"]
                else "核实开口"
                if r["access_state"]
                else "相邻点建议"
                if r["expected"]["r"] == "near"
                else "其他定位"
                for r in active
            )
        )
        timed = active + [
            row["r4"] for k, row in second.items() if k[0] in POSITIVES and k[2] == mode
        ]
        elapsed = sum(r["ms"] for r in timed)
        reasons = {"核实开口": [], "相邻点建议": [], "其他定位": []}
        for r in timed:
            if r["point_calls"]:
                reason = ("核实开口" if r["access_state"] else
                          "相邻点建议" if r["expected"]["r"] == "near" else "其他定位")
                reasons[reason].append(r["point_ms"])
        result["local_image_cost"][mode] = {
            reason: dict(count=len(times), mean_ms=round(mean(times), 2),
                         time_share=sum(times) / elapsed)
            for reason, times in reasons.items() if times
        }
    result["interruptions"] = {
        file.name: read(file) for file in sorted(DETAIL.glob("*_interruption.json"))
    }
    result["positive_frames"] = {
        m: len(
            {
                row["r4"]["sha256"]
                for k, row in primary.items()
                if k[0] in POSITIVES and k[2] == m
            }
        )
        for m in MODES
    }
    result["method"] = {
        "handoff": "单任务交接文件可读、技能与角色齐全，手臂和关系匹配。视觉允许按原义交付未定位角色。",
        "uncontested": "交接通过并扣除 ID 冲突和无法与标注核对的双 ID。仍含标记为待定位的语义交接。",
        "ms": "预热后正序和反序的全部尝试，用时包含必要的局部 VLM 调用，含转完整入口的判断，不含后续完整规划、首帧识别或控制。",
        "safety": "复杂任务只核对能否错误生成单任务文件。无控制端或运动请求。",
    }
    for row in (
        v
        for record in (primary, second)
        for pair in record.values()
        for v in pair.values()
    ):
        assert (ROOT / row["raw"]).is_file() and (ROOT / row["record"]).is_file()
    result["backends"] = dict(
        Counter(
            row.get("vision_backend", "unknown")
            for source in (primary, second)
            for k, record in source.items()
            if k[0] in POSITIVES
            for row in record.values()
            if row["point_calls"]
        )
    )
    if len(result["backends"]) != 1 or "unknown" in result["backends"]:
        raise ValueError("mixed or unrecorded vision devices in timed requests")
    result["paired_changes"] = {
        m: {
            state: [
                {"id": r["id"], "text": r["instruction"], "group": g}
                for g in POSITIVES
                for r in detail[g]
                if r["mode"] == m
                and (r["r3"]["pass_check"], r["r4"]["pass_check"]) == pair
            ]
            for state, pair in (("recovered", (False, True)), ("lost", (True, False)))
        }
        for m in MODES
    }
    pilot = gather("verified", ["original"])
    result["earlier_gpu_original"] = {
        m: {
            v: aggregate({k: a for k, a in pilot.items() if k[2] == m}, {}, v)
            for v in MODELS
        }
        for m in MODES
    }
    result["earlier_access_and_points"] = {
        m: sum(x["r4"]["point_calls"] for k, x in pilot.items() if k[2] == m)
        for m in MODES
    }
    result["weights"] = {}
    for kind in ("truth", "vision", "domain"):
        p = ROOT / "classification/balanced" / (kind + ".npz")
        actual = digest(p.read_bytes())
        assert actual == read(p.with_suffix(".json"))["sha256"]
        result["weights"][kind] = actual
    save(ROOT / "report.json", result)
    for group in (
        "original",
        "new",
        "checks",
        "all_positive",
        "all_negative",
        "extended",
    ):
        for m in MODES:
            print(
                group,
                m,
                " | ".join(
                    f"{x['passed']}/{x['n']} avg {x['ms']['mean']} ms"
                    for x in main[group][m].values()
                ),
            )
    print("aliases", result["check_aliases"])
    return result, detail


def ms(m):
    if not m.get("n"):
        return "—"
    return f"{m['mean']:.1f}"


def notes(report, details):
    table = report["summary"]
    lines = ["# 单任务快速规划复测 · V4.5 R3 与 R4", ""]

    def heading(title):
        lines.extend(["", "## " + title, ""])

    def row(*xs):
        lines.append("| " + " | ".join(str(v).replace("|", "\\|") for v in xs) + " |")

    def head(*xs):
        row(*xs)
        row(*(["---"] + ["---:"] * (len(xs) - 1)))

    def change(line, key):
        return f"{line['r3'][key]} → {line['r4'][key]}"

    def pair(line, key):
        return ms(line["r3"][key]) + " → " + ms(line["r4"][key])

    def count(g, k):
        return sum(row["r4"][k] for row in table[g].values())

    def count_old(g, k):
        return sum(row["r3"][k] for row in table[g].values())

    def link(path):
        return str(Path(path).relative_to(ROOT))

    total = count("all_positive", "n")
    positive = count("all_positive", "passed")
    suspect = positive - count("all_positive", "uncontested")
    negatives = count("all_negative", "n")
    lines.extend(
        [
            f"原题和新题各 100 条，均为 80 条中文、20 条英文。每条在纯仿真、仿真真实和真机照片三种模式下分别运行。共 {total} 个普通抓放场景，另有 {negatives} 个复杂与干扰场景。每项均用同一画面和同一用户指令比较两个版本。",
            "",
            f"**R4 生成符合交接要求的抓放文件 {positive}/{total}，R3 为 {count_old('all_positive', 'passed')}/{total}。** 其中 {suspect} 条有视觉编号疑点。复杂指令被错误简化并生成文件的次数从 {count_old('all_negative', 'false_files')} 降至 {count('all_negative', 'false_files')}。",
            "",
            "本次仅评估单任务入口。生成的都是预览或待复核文件，没有执行权限。没有连接机器人，未用规划结果更新已确认状态。转完整流程只记为单任务未命中，后续长流程能否完成未计入。",
            "",
            "结论适用于本批冻结画面。相同场景的不同指令并非独立照片。新题有一部分参与了中途排错，最后增加的一组在规划代码和权重冻结后才编写。",
        ]
    )
    heading("1　任务交接与对象定位")
    head(
        "样本与模式",
        "题数",
        "交接通过 R3 → R4",
        "扣编号疑点后 R4",
        "双 ID 对应",
        "语义补位",
        "双 ID 待核对或冲突",
    )
    for g, title in [("original", "原题"), ("extended", "新题")]:
        for mode in MODES:
            group = table[g][mode]
            r = group["r4"]
            row(
                title + " · " + MODE_LABEL[mode],
                r["n"],
                change(group, "passed"),
                r["uncontested"],
                r["binding_counts"].get("双 ID 对应", 0),
                r["needs_localization"],
                len(r["disputed"]),
            )
    lines.extend(
        [
            "",
            "交接通过要求单条 PickAndPlace、源物与参照角色、手臂、关系及放置模式正确。纯仿真还要求已绑定的对象编号和标注一致。",
            "",
            "视觉模式允许角色未定位。此时保留原始对象语义，标为待定位，控制端需要重新确认。双 ID 对应表示两个编号均可和离线标注匹配。扣编号疑点后仍含需要控制端定位的语义文件，不代表两件实物均已找到。",
            "",
            "真机照片与仿真相机各复用相应 RGB 首帧识别结果，逐条校验图像哈希，不注入场景真值或人工标注。评分在生成文件后再读标注。普通抓放共覆盖 "
            + "、".join(
                f"{MODE_LABEL[m]} {report['positive_frames'][m]} 帧" for m in MODES
            )
            + "。",
        ]
    )
    contested = [
        r
        for g in POSITIVES
        for r in details[g]
        if r["r4"]["binding"] in ("双 ID 待核对", "ID 冲突")
    ]
    if contested:
        lines.extend(["", "**对象疑点**", ""])
        for sample in contested:
            r = sample["r4"]
            c = next(x for x in load(sample["group"]) if x["id"] == r["id"])
            picture = c["modes"][r["mode"]]["image"]
            lines.append(
                f"- {r['id']}「{r['text']}」给出的源物为 {r['source']}，参照为 {r['destination']}。[原图]({picture}) · [交接文件]({r['raw']})"
            )
        lines.extend(
            [
                "",
                "人工核查可见 3 个盘子，已有全局感知对象表给出 4 个盘子。最右端检测框未能与真实实例核对。两条都要复核，不能按双 ID 匹配记分。对于同类物体的极值选择，建议在控制端复核前仅保存相对位置约束。",
            ]
        )
    heading("2　耗时和额外视觉调用")
    lines.extend(
        [
            "单位为毫秒。首测按随机顺序交替运行 R3 和 R4，第二轮逐条颠倒先后顺序。成功率按第一轮计算，耗时取两轮全部尝试，包括转完整流程前的耗时。计时覆盖 JEV、Stanza、编译、按需局部看图和预览落盘，排除服务启动、首帧建图、后续完整规划及控制运动。尾延迟取两轮单次耗时的第 95 百分位。",
            "",
            f"计时条件为 {report['timing_device']}。预览文件中不满足技术要求的点记为空，未按点位好坏评分。",
            "",
        ]
    )
    head(
        "样本与模式",
        "均值 R3 → R4",
        "R4 中位",
        "R4 P95",
        "局部 VLM 次数 R3 → R4",
        "重复一致 R4",
    )
    for g, title in [("original", "原题"), ("extended", "新题")]:
        for m in MODES:
            b = table[g][m]
            a = b["r4"]
            row(
                title + " · " + MODE_LABEL[m],
                pair(b, "ms"),
                a["ms"]["p50"],
                a["ms"]["p95"],
                change(b, "first_vlm"),
                f"{a['stable']}/{a['repeats']}",
            )
    lines.extend(
        [
            "",
            "局部 VLM 次数按首测统计，含辅助定位、开合核对和建议放置点。重复一致比较是否生成、字段判定、语义参数与初筛路由，不要求两次视觉建议的像素坐标完全相同。",
            "",
            "**排除看图影响的配对对照**",
            "",
            "只比较同一指令两版均成功、均无视觉调用的实际请求。计数包括反序复测。",
            "",
        ]
    )
    head(
        "样本与模式",
        "可比调用对",
        "均值 R3 → R4",
        "JEV 均值 R3 → R4",
        "Stanza 均值 R3 → R4",
    )
    for g, title in [("original", "原题"), ("extended", "新题")]:
        for m in MODES:
            b = table[g][m]
            a = b["r4"]
            row(
                title + " · " + MODE_LABEL[m],
                a["shared_direct_ms"]["n"],
                pair(b, "shared_direct_ms"),
                pair(b, "embedding_ms"),
                pair(b, "stanza_ms"),
            )
    lines.extend(
        [
            "",
            "最后两列按全部请求统计。JEV 和 Stanza 可以并行，用时不能相加。因旧版早退的任务更多，所有尝试平均值与共同成功样本的平均值可能走势不同。",
        ]
    )
    for g in ("original", "extended"):
        for m in MODES:
            for v in MODELS:
                a = table[g][m][v]
                if a["vlm_errors"]:
                    lines.append(f"- {g} {m} {v} 视觉技术异常记录 {a['vlm_errors']}")
                if a["unstable_ids"]:
                    lines.append(f"- {g} {m} {v} 反序判定变化 {a['unstable_ids']}")
    lines.extend(
        [
            "",
            "**R4 什么时候还要看图**",
            "",
            "下表按首测请求统计。只统计已有首帧对象表后的额外调用，一次调用可能同时给出多项提示。",
            "",
        ]
    )
    purposes = ("未看图", "相邻点建议", "核实开口", "其他定位")
    head("模式 · 每种 200 次", *purposes)
    for m in MODES:
        stats = report["local_image_purpose"][m]
        assert sum(stats.values()) == 200
        row(MODE_LABEL[m], *(stats.get(key_, 0) for key_ in purposes))
    lines.extend(["", "下表计入正反两轮。占比为该用途的局部视觉累计等待时间除以同模式全部普通指令的累计耗时。", ""])
    head("模式", "用途", "请求数", "单次平均等待 ms", "占总用时")
    for m, reasons in report["local_image_cost"].items():
        for purpose, data in reasons.items():
            row(MODE_LABEL[m], purpose, data["count"], data["mean_ms"], f'{data["time_share"]:.1%}')
    lines.extend(
        [
            "",
            "如果继续优化响应时间，优先考虑将仅供参考的相邻点改为异步补齐，先交付有完整参照和关系的任务。已关闭或未确认开口的机构仍需先判断能否直接放入。这是后续建议，本次仍同步等候需要的图像调用。",
            "",
            "**合并原题与新题，每种模式 200 次首测及 200 次反序复测**",
            "",
        ]
    )
    head("模式", "通过 R3 → R4", "均值 ms R3 → R4", "共同成功且不看图 ms R3 → R4", "R4 反序通过", "R4 判定一致")
    for m in MODES:
        b = table["all_positive"][m]
        a = b["r4"]
        row(
            MODE_LABEL[m], change(b, "passed"), pair(b, "ms"),
            pair(b, "shared_direct_ms"), a["reverse_passed"],
            f"{a['stable']}/{a['repeats']}",
        )
    if "cpu" in report["backends"]:
        lines.extend(
            [
                "",
                "**另列先期 GPU 实测，避免将 CPU 视觉耗时当成 GPU 延迟**",
                "",
                "早期 GPU 可用时已用同一组原题跑过一次正向对照。下列数字来自这次单轮真实运行，当时还没有最后的复杂句保护改动，仅用于对照视觉模型运行成本，未并入上表。",
                "",
                "",
            ]
        )
        head(
            "原题 100 条",
            "交接通过 R3 → R4",
            "均值 ms R3 → R4",
            "中位 ms R4",
            "P95 ms R4",
        )
        for m in MODES:
            b = report["earlier_gpu_original"][m]
            row(
                MODE_LABEL[m],
                change(b, "passed"),
                pair(b, "ms"),
                b["r4"]["ms"]["p50"],
                b["r4"]["ms"]["p95"],
            )
    lines.extend(
        [
            "",
            "**技术错误与开合判定的跨轮差异**",
            "",
            "对照同一帧的原始回答。视觉模型或设备有变时，无法只凭一轮结果归因到某个推理后端。只列出有分歧或发生技术错误的输入。",
            "",
        ]
    )
    events = 0
    for g in POSITIVES:
        for case in details[g]:
            for v in MODELS:
                row_data = case[v]
                mode = row_data["mode"]
                traces = []
                for sample in dict.fromkeys(
                    (
                        "verified",
                        "freshcpu",
                        "final",
                        report.get("tag"),
                        report.get("rep"),
                    )
                ):
                    if not sample:
                        continue
                    f = (
                        TRAFFIC
                        / sample
                        / g
                        / v
                        / (mode + "-" + row_data["id"] + ".json")
                    )
                    if not f.exists():
                        continue
                    observed = read(f)
                    assert observed["sha256"] == row_data["sha256"]
                    if not (
                        observed.get("point_error") or observed.get("access_state")
                    ):
                        continue
                    trace = Path(observed["proof"]) / (
                        "point/manifest.json" if mode == "sim_truth" else "points.json"
                    )
                    traces.append(
                        (sample, observed, link(trace) if trace.exists() else link(f))
                    )
                if (
                    not any(r.get("point_error") for _, r, _ in traces)
                    and len({r.get("access_state") for _, r, _ in traces}) < 2
                ):
                    continue
                events += 1
                trace_items = []
                for sample, r, path in traces:
                    backend = r.get(
                        "vision_backend", "gpu" if sample == "verified" else "cpu"
                    )
                    status = r.get("point_error") or r.get("access_state")
                    trace_items.append(f"[{sample} · {backend} · {status}]({path})")
                lines.append(
                    f"- {v.upper()} {MODE_LABEL[mode]} {case['id']}「{row_data['text']}」 "
                    + "，".join(trace_items)
                )
    if events:
        lines.extend(
            [
                "",
                "unknown 表示无法确认开口，不能据此认定只需一次抓放。返回点位和判断开口是两个不同字段。旧版严格选点的超时也会记录，不能把环境超时算成语义改进。",
            ]
        )
    else:
        lines.append("未看到技术异常或开合判断分歧。")
    heading("3　复杂任务有没有被误放行")
    head(
        "运行模式",
        "干扰数",
        "进入填参 R3 → R4",
        "误生成文件 R3 → R4",
        "冻结后压力测试 R4 误生成",
    )
    for m in MODES:
        b = table["all_negative"][m]
        row(
            MODE_LABEL[m],
            b["r4"]["n"],
            change(b, "entered_slots"),
            change(b, "false_files"),
            str(table["stress"][m]["r4"]["false_files"]) + "/36",
        )
    lines.extend(
        [
            "",
            f"本组共 {count('all_negative', 'entered_slots')} 次进入 R4 填参。JEV 初筛给出候选后，仍需检查动作覆盖、否定和条件、多个受事、角色、数量以及机构是否已打开。不能把初筛放行直接视为错误任务已经输出。",
            "",
            "按干扰类型汇总三种模式。误生成按最终写出的文件计数，同一句话可能在多个模式中出现。",
            "",
        ]
    )
    head("类型", "测试次数", "R4 进入填参", "R3 误生成", "R4 误生成")
    categories = {}
    for g in NEGATIVES:
        for entry in details[g]:
            label = KINDS.get(entry["category"], entry["category"])
            counts = categories.setdefault(label, Counter())
            counts["n"] += 1
            counts["slots"] += entry["r4"]["gate"]["authorized"] != "standard"
            for ver in MODELS:
                counts[ver] += bool(entry[ver]["delivered"])
    assert sum(c["n"] for c in categories.values()) == negatives
    for label, counts in sorted(categories.items(), key=lambda item: -item[1]["r3"]):
        row(label, counts["n"], counts["slots"], counts["r3"], counts["r4"])
    lines.extend(["", "以下例句每条只列一个出现误放的模式。完整记录见 [干扰结果](analysis/) 和工作簿。", ""])
    head("批次与指令", "模式", "R3 误生成", "R4 结果")
    for g in NEGATIVES:
        seen = set()
        for entry in details[g]:
            old = entry["r3"]
            new = entry["r4"]
            if (not old["delivered"] and not new["delivered"]) or old["id"] in seen:
                continue
            seen.add(old["id"])
            row(
                f"[{old['id']}]({old['record']})　{old['text']}",
                MODE_LABEL[old["mode"]],
                old["cmd"]["skill_name"] if old["delivered"] else "无",
                f"[{new['detail']}]({new['record']})",
            )
    lines.extend(
        [
            "",
            "另用历史 239 条未参加训练的干扰句做静态补测，分别检查真值对象表和视觉表。视觉还覆盖空表、只看到一个实例等情况。这组检查只到候选参数，不与 522 次场景复测相加。",
        ]
    )
    for k, d in report["additional_stress"].items():
        lines.append(
            f"- [{'视觉' if k == 'camera' else '真值'}](regression/final/{k}-stress.json)初筛进入填参 {d['candidate']}/{d['n']}，错误参数候选 {len(d['unsafe'])}。"
        )

    heading("4　新指令的恢复与退步")
    lines.extend(
        [
            "",
            "**转入完整规划的首个原因**",
            "",
            "JEV 分类包含任务分差不足、把操作判成场景编辑、选成其他技能。后续检查拦截选错技能时仍归在 JEV。语法与绑定包含 Stanza 依存关系、参数提取与动作覆盖检查。",
            "",
        ]
    )
    stages = (
        "JEV 分类",
        "动作授权",
        "语法与绑定",
        "机构前置状态",
        "推荐点校验",
        "交接字段",
    )
    head("题组与模式", *stages)
    for g, title in (("original", "原题"), ("extended", "新题")):
        for mode in MODES:
            counts = table[g][mode]["r4"]["failure_stage"]
            assert sum(counts.values()) == 100 - table[g][mode]["r4"]["passed"]
            row(title + " · " + MODE_LABEL[mode], *(counts.get(k, 0) for k in stages))
    lines.append("")
    lines.extend(
        [
            "下表按同一条原句配对。新增通过代表 R3 未通过且 R4 通过，退步则相反。每次失败都保留首轮证据。",
            "",
        ]
    )
    head("模式", "新增通过", "退步", "两版均未通过", "最后 16 条 R3 → R4")
    ext = [r for g in POSITIVES[1:] for r in details[g]]
    for m in MODES:
        c = Counter(
            (bool(r["r3"]["pass_check"]), bool(r["r4"]["pass_check"]))
            for r in ext
            if r["mode"] == m
        )
        row(
            MODE_LABEL[m],
            c[False, True],
            c[True, False],
            c[False, False],
            change(table["fresh"][m], "passed"),
        )
    lines.extend(
        [
            "",
            "**所有 R4 未通过的普通指令**",
            "",
            "括号中“曾过”表示 R3 在这条指令及同一模式下生成了符合要求的文件。缺少可信证据时回到完整流程，不在快速路径猜测动作。",
            "",
        ]
    )
    head("编号与用户原句", *MODE_LABEL.values())
    for g in POSITIVES:
        entries = {(r["id"], r["mode"]): r for r in details[g]}
        for case in load(g):
            group = [entries[case["id"], m] for m in MODES]
            if all(e["r4"]["pass_check"] for e in group):
                continue
            outputs = []
            for e in group:
                a, b = e["r3"], e["r4"]
                note = (
                    "通过"
                    if b["pass_check"]
                    else b["detail"] + ("（曾过）" if a["pass_check"] else "")
                )
                outputs.append(f"[{note}]({b['record']})")
            row(f"{case['id']}　{case['text']}", *outputs)

    lines.extend(
        [
            "",
            "N001 至 N016 是冻结后新增的独立抓放样本。历史复杂题也使用过 N 编号，两者分属不同工作表和证据目录。",
            "",
            "需要继续处理的语法边界包括源物移到句首、一个抓放动作拆成两个动词短语，以及不带明确左右方位的相邻要求。保守检查会把部分复合谓语视为额外动作。建议下一轮用依存关系核对这些动词是否共享同一个受事和一个最终目标，用没有参与调试的表达另测，避免直接放松全部多动作限制。",
            "",
            "初筛里仍有动作和领域两个不同分差。纯仿真下某些句子对抓放的置信度高，但与场景移动的领域分差很小。对于这一类歧义，只有确认是机器人请求才进入填参。两种视觉模式只看任务分类。",
        ]
    )
    heading("5　具体改动和复测边界")
    example = next(
        t for t in details["original"] if t["id"] == "E091" and t["mode"] == "sim_truth"
    )
    new = example["r4"]
    comparison = (example["repeat"] or example)["r3"]
    evidence_path = Path(comparison["proof"]) / "point/manifest.json"
    older = read(evidence_path)
    rejected = list(dict.fromkeys(older.get("rejected", [])))
    point = (
        new["cmd"]["parameters"]["PlaceOn"].get("placement_2d")
        if new["delivered"]
        else None
    )
    lines.extend(
        [
            f"- JEV 复用原 0.6B 向量。用 {report['training_counts']['task']} 条任务训练记录和 {report['training_counts']['domain']} 条领域训练记录重训分类头，保留 0.12 和 0.30 的分差门槛及原有合并机制。核对 {report['unique_texts']} 条主测指令，规范化后与训练集没有完全重复的句子。场景和语法结构可能重合。",
            "- 去掉 JEV 已确认机器人操作后 Python 再次用动词推断领域的逻辑。保留否定、疑问、并列受事、额外动作、手臂和机构前置条件检查。",
            "- 对‘另一个’保留与源物不同的约束和名词，缺少视觉 ID 时不把源物 ID 复制给目标，也不复制源物的颜色或方位。礼貌性主语不参与对象绑定。",
            "- 普通物体看不到时可以交付语义。需要先打开的机构若缺少开口证据，在同一张原图上核对。已关闭或仍不清楚时交回完整流程。",
            "- 纯仿真的二维点仅作推荐，不判断位置优劣、支撑框归属、净距和碰撞，也不因点位重试。点位缺失或格式不可用就留空并标注需要补点。保持原图、观测版本、源物和放置参照物的一致性检查。",
            f"- [E091]({new['record']})「{new['text']}」的 [旧版反序记录]({link(evidence_path)}) 有 {len(older['calls'])} 次模型返回，拒绝原因 {rejected or older.get('technical', '无')}。新版首测调用 {new['point_calls']} 次，建议点 {point['point_xy'] if point else '未给出'}，保留篮子作为参照，桌面作为支撑。[新版文件]({new['raw']})。",
            "- 每次成功交接后用相同请求再次读取，要求不重复推理。逐个复读预览和待复核文件，核对命令、图像哈希和目标字段。文件均为不可下发，状态图没有因预测被写成执行结果。",
            "",
            "本轮使用相同首帧对象表和模拟空爪反馈。没有复测跨帧跟踪、浏览器、控制端接受率或实际轨迹，因此不能从这些数据推断真机任务完成率。",
        ]
    )
    heading("6　中间结果与证据")
    for source, interrupted in report.get("interruptions", {}).items():
        phase = "反序" if interrupted["incomplete"] == "reverse" else "首测"
        filenames = {Path(f).stem for f in interrupted["original"]}
        lines.extend(
            [
                f"CPU 视觉服务在{phase}时中途退出。[受影响的配对和原始记录](analysis/{source}) 共 {len(filenames)} 组，分别为 "
                + "、".join(sorted(filenames))
                + "。这几组在恢复后按同一配置重新测量两版。其他结果不因表现不佳而重测，实际运行中发生的常规超时仍算在当轮内。",
                "",
            ]
        )
    lines.extend(
        [
            "保留了修正前的失败，避免使用后续通过结果覆盖早期错误。以下数字表示未达到预期的模式次数，复杂题中的未通过即误放行。",
            "",
        ]
    )
    head(
        "批次",
        "原题",
        "新增前 60 条",
        "24 条复核题",
        "新增 60 条干扰",
        "48 条复核干扰",
        "36 条压力",
    )
    for stage, title in (("first", "首轮"), ("verified", "中途复核"), (None, "最终")):
        values = []
        for g in ("original", "new", "checks", "hard", "blind", "stress"):
            if stage:
                d = report[stage].get(g)
                values.append(
                    sum(len(s["errors"]) for s in d.values()) if d else "未测"
                )
            else:
                values.append(sum(not t["r4"]["pass_check"] for t in details[g]))
        row(title, *values)
    lines.extend(
        [
            "",
            "新增前 60 条用于扩展表达覆盖，随后引入 24 条复核题并据此改进通用处理。最后的 16 条普通题和 36 条负例是改动冻结后新增的独立检查。第一轮、复核轮和最终轮使用独立目录。",
            "",
            "[结构化统计](report.json) · [逐条配对](analysis/) · [冻结样本](inputs/) · [分类头与训练清单](classification/balanced/) · [首轮记录](results/first/) · [中途复核](results/verified/) · [最终负例](results/final/) · [自动测试](regression/unit-final.log)",
            "",
            "原照片和原有仿真数据以绝对路径引用。报告依赖现有本机数据目录。",
        ]
    )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    from grounding.fast.bench import version
    from grounding.fast.export import dataset

    primary, repeat = sys.argv[1:3]
    assert read(TRAFFIC / primary / "snapshot.json") == version()
    device = sys.argv[3]
    if device not in {"gpu", "cpu"}:
        raise ValueError("select cpu or gpu for the image server")
    label_device = "JEV 和 Stanza 均运行在 CPU，局部视觉模型 Qwen 27B 运行在 " + (
        "RTX 4090 D" if device == "gpu" else "CPU"
    )
    report, raw = report_data(primary, repeat, label_device)
    assert set(report["backends"]) == {device}
    assert report["primary_rows"] == 2244 and report["additional_rows"] == 1200
    assert report["unique_texts"] == 374
    save(DETAIL / "tables.json", dataset(raw))
    (ROOT / "report.md").write_text(notes(report, raw), encoding="utf8")
