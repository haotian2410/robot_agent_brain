"""Static, reproducible measurement appendix. No inference or planning."""

from locked_r2 import R2, ROOT, checked
from paths46 import read

GROUPS = {
    "history": "历史编辑预检",
    "history_add": "其中新增",
    "history_remove": "其中删除",
    "history_update_properties": "其中改色",
    "continued": "历史连续回放",
    "edits": "旧专项",
    "edits_add": "其中新增",
    "prior_default": "原新增 · 位置不限",
    "prior_region": "原新增 · 桌面区域",
    "prior_relative": "原新增 · 相对摆放",
    "edits_remove": "其中删除",
    "edits_update_properties": "其中改色",
    "fresh": "新增单步",
    "absolute": "桌面区域新增",
    "relative": "相对物体新增",
    "initial_state": "空容器新增",
    "color": "单目标改色",
    "remove": "单目标删除",
    "supplement": "补充口语",
    "move_absolute": "桌面区域移动",
    "move_relative": "相对物体移动",
    "move_robot": "明确机械臂移动",
    "absolute_metric": "按世界 X、Y 新增",
    "relative_metric": "按中心距新增",
    "robot": "旧机器人专项",
    "robot_ordinary": "普通抓放",
    "robot_other": "抓起与开关",
    "robot_visual": "视觉放置",
}
VERSIONS = ("old", "new")


def ratio(k, n):
    return f"{k}/{n}（{100 * k / n:.1f}%）" if n else "—"


def duration(d, k="mean"):
    return f"{d[k]:,.1f}" if k in d else "—"


def link(path, title):
    return f"[{title}]({path})"


def plain(v):
    return str(v).replace("|", "／").replace("\n", " ")


def make():
    checked()
    data = read(R2 / "audit/all.json")
    book = data["summary"]
    other = data["other"]
    traces = read(R2 / "audit/trace.json")["rows"]
    out = []
    emit = out.append

    def table(head, rows):
        emit("|" + "|".join(head) + "|")
        emit("|" + "|".join("---" for _ in head) + "|")
        for row in rows:
            assert len(row) == len(head), row
            emit("|" + "|".join(map(plain, row)) + "|")
        emit("")

    def both(s, f):
        return " → ".join(str(f(s[t])) for t in VERSIONS)

    def success(r):
        return ratio(r["final"], r["n"]) if "final" in r else "—"

    emit("# 分项数据与证据索引\n")
    emit(
        "所有箭头从原 V4.6 指向本轮隔离版。子项与合计有重叠，不能相加。预检与机器人模块只做预览，未调用后续完整流程的场次不填写最终成绩。\n"
    )
    emit("## 命中、受理和回退\n")
    table(
        ["样本", "有效快路命中", "快路受理正确", "计入回退的最终正确", "生成调用数"],
        [
            (
                name,
                both(g, lambda v: ratio(v["hit"], v["n"])),
                both(g, lambda v: ratio(v["hit"], v["accept"])),
                both(g, success) if "final" in g["old"] else "—",
                both(g, lambda v: v.get("calls")) if "calls" in g["old"] else "—",
            )
            for key, name in GROUPS.items()
            for g in [book[key]]
        ],
    )
    emit(
        "普通移动、精确坐标和中心距只考核最终结果。这三类未启用编辑快路。机器人专项中四条已按位移约定转交编辑，保留在逐条记录里。\n"
    )
    emit(
        "连续回放按历史最终场景一致性计分。下面把前置场景不同的记录逐条列出，避免将同一份结果误认为满足了每个前置条件。\n"
    )
    emit("### 连续会话中的前置差异\n")
    table(
        ["编号", "用户原句", "前置差异的 ID", "退出原因", "编辑模型", "提交核查"],
        [
            (
                link(r["new"]["proof"], r["id"]),
                r["text"],
                ", ".join(map(str, d["preexisting_diffs"])),
                r["new"]["why"],
                " ".join(link(c["path"], "原始输出") for c in d["calls"]),
                (
                    "无颜色证据仍在回退后删除物体，终态相符也有风险"
                    if d["unconfirmed_color_removal"]
                    else "只比本轮新增，除分配编号外一致，整场景仍计不一致"
                    if d["same_addition_only"]
                    else "需进一步核对"
                ),
            )
            for r in data["continued"]
            for d in [r["new"].get("prestate_diff")]
            if d
        ],
    )
    emit("## 补充口语的五个分组\n")
    emit("这 40 条独立表达在正式方案冻结后另行编写，单列报告。没有根据该批输出修改参数处理或阈值。\n")
    table(
        ["内容", "有效命中", "受理正确", "含回退最终正确", "平均耗时（毫秒）"],
        [
            (
                GROUPS[k],
                both(g, lambda r: ratio(r["hit"], r["n"])),
                both(g, lambda r: ratio(r["hit"], r["accept"])),
                both(g, success),
                both(g, lambda r: duration(r["all"])),
            )
            for k in ("absolute", "relative", "initial_state", "color", "remove")
            for g in [book["supplement_" + k]]
        ],
    )
    emit("## 中英文分开核对\n")
    table(
        ["样本", "语言", "有效命中", "受理正确", "最终正确"],
        [
            (
                GROUPS[k],
                name,
                both(g, lambda r: ratio(r["hit"], r["n"])),
                both(g, lambda r: ratio(r["hit"], r["accept"])),
                both(g, success),
            )
            for k in ("edits", "fresh", "supplement")
            for lang, name in (("zh", "中文"), ("en", "英文"))
            for g in [book[k + "_" + lang]]
        ],
    )
    emit("## 耗时，单位为毫秒\n")
    emit(
        "每条数据从提交当前指令到隔离 Brain 生成结果为止，含生成式回退和临时世界写入。历史预检、机器人模块预览只测模块，不能与连续会话的总耗时直接比较。P95 使用排序后的向上取整分位数。\n"
    )
    table(
        ["样本", "平均", "P50", "P95", "直接受理的平均", "仅语义 P95"],
        [
            (
                name,
                *[both(g, lambda r, part=p: duration(r["all"], part)) for p in ("mean", "p50", "p95")],
                both(g, lambda r: duration(r["fast_total"])),
                both(g, lambda r: duration(r["fast_semantic"], "p95")),
            )
            for key, name in GROUPS.items()
            for g in [book[key]]
        ],
    )
    emit("## 相同输入上耗时变化的来源\n")
    emit("分组以是否进入快路为准。节省为原耗时减新耗时，负值表示本轮增加的时间。\n")
    table(
        ["样本", "受理变化", "条数", "平均毫秒", "合计节省秒"],
        [
            (
                GROUPS[name],
                label,
                s["n"],
                both(s, lambda q: duration(q["ms"])),
                f"{s['saved_ms'] / 1000:.2f}",
            )
            for name in ["continued", "edits", "fresh", "supplement"]
            for k, label in [
                ("both_fast", "两版都受理"),
                ("newly_fast", "新版新受理"),
                ("lost_fast", "新版退出"),
                ("both_slow", "两版都退出"),
            ]
            for s in [book[name]["paired"].get(k)]
            if s
        ],
    )
    trials = other.get("sem_repeats")
    if trials:
        emit("## 独立三轮暖机复测\n")
        emit(
            "每轮先打乱顺序，再交错新旧版。只运行一次分类、提取、绑定与本地预检，不重跑 27B。历史 95 条中 1 条在请求前有未解决的目标，不进入分类计时。漂移统计同版三次的决定、原因或预览指纹出现过差异的样本数。\n"
        )
        table(
            [
                "样本",
                "每版调用数",
                "直接受理次数",
                "受理语义 P50",
                "受理语义 P95",
                "含预检平均",
                "漂移样本",
            ],
            [
                (
                    GROUPS[name],
                    t["new"]["n"],
                    both(t, lambda v: v["accepted"]),
                    both(t, lambda v: duration(v["semantic"], "p50")),
                    both(t, lambda v: duration(v["semantic"], "p95")),
                    both(t, lambda v: duration(v["total_fast"])),
                    both(t, lambda v: len(v["drift"])),
                )
                for name, t in trials.items()
            ],
        )
    emit("## 新版未命中的历史可比项\n")
    table(
        ["编号", "用户原句", "类别", "首次退出", "给定正确操作后"],
        [
            (
                v["id"],
                v["text"],
                v.get("cohort") or "此前直接受理",
                v["current"],
                v["oracle"].get("exit") or v["oracle"].get("alignment") or "—",
            )
            for v in data["factorial"]["results"]
            if not v["new_new"]["hit"]
        ],
    )
    emit("## 在同一现场交叉交换分类头和参数处理\n")
    emit(
        "每组复用首次分词和两个编辑头各自的真实决策，离线运行四种组合的编辑预检。表内为参数和场景都核对通过的数量。混合组合仅做定位，没有向正式服务提交或更改原始成绩。\n"
    )
    order = ("old_old", "new_old", "old_new", "new_new")
    table(
        ["样本", "条数", "旧版", "只换分类头", "只换参数与绑定", "两项都换", "同版预检与联测不符"],
        [
            (
                link("round2/factorial.json", GROUPS["history"]),
                book["history"]["old"]["n"],
                *[data["factorial"]["counts"][k] for k in order],
                "无",
            ),
            *[
                (
                    link("round2/audit/factorial-" + name + ".json", GROUPS[name]),
                    book[name]["old"]["n"],
                    *[v[k]["hit"] for k in order],
                    "、".join({i for k in order for i in v[k]["differs_from_paired"]}) or "无",
                )
                for name, v in other["factorial_preflight"].items()
            ],
        ],
    )
    emit("## 分类与参数分别有多少优化空间\n")
    emit(
        "对新版未走快路的单步编辑只指定正确操作类型，复用当时的 Stanza 输出、场景和 OLS。再次预检仍需核对场景变化。这些结果只用于归因，未计入命中，也没有放宽门槛。\n"
    )
    table(
        ["组别", "新版退出", "给操作后通过", "给操作后仍退出或不符", "未通过原因与编号"],
        [
            (
                link("round2/audit/oracle-" + key + ".json", GROUPS[key]),
                len(rows),
                sum(v["matched"] for v in rows),
                sum(not v["matched"] for v in rows),
                "、".join(
                    v["id"] + " " + (v.get("reason") or "参数不符") for v in rows if not v["matched"]
                )
                or "—",
            )
            for key, rows in other["given_operation"].items()
        ],
    )
    emit("## 两版之间失去的命中\n")
    for key, source in [
        ("history", "history"),
        ("continued", "continued"),
        ("edits", "edits"),
        ("fresh", "fresh"),
        ("supplement", "supplement"),
    ]:
        lost = set(book[key]["lost"])
        emit(f"**{GROUPS[key]}**  {len(lost)} 条\n")
        if lost:
            table(
                ["编号", "指令", "新退出原因", "新版结果"],
                [
                    (
                        link(x["new"]["proof"], x["id"]),
                        x["text"],
                        x["new"].get("why") or "—",
                        x["new"].get("status", "仅预检"),
                    )
                    for x in data[source]
                    if x["id"] in lost
                ],
            )
    emit("## 口语回退与参数诊断\n")
    emit(
        "残留字段来自原始参数记录。无法解释的词可能是礼貌语、量词或具体限制，表内保持原判。最后一列按实际场景变化与独立预期核对。\n"
    )
    table(
        ["编号", "输入", "首次退出原因", "残留字段", "最终结果"],
        [
            (
                link(x["new"]["proof"], x["id"]),
                x["text"],
                x["new"].get("why") or "—",
                x["new"].get("extra") or "—",
                "通过" if x["new"]["correct"] else ", ".join(x["new"]["errors"]),
            )
            for x in data["supplement"]
            if not x["new"]["hit"]
        ],
    )
    emit("## 机器人原有的错误参数\n")
    table(
        ["编号", "用户原句", "错误字段", "预期", "新版实际"],
        [
            (
                link(x["new"]["proof"], x["id"]),
                x["text"],
                ", ".join(x["new"]["errors"]),
                x["expected"],
                x["new"]["params"],
            )
            for x in data["robot"]
            if x["eligible"] and x["new"]["fast"] and not x["new"]["hit"]
        ],
    )
    emit("## 精确新增的证据\n")
    emit(
        "比较旋转后包围盒的几何中心。世界坐标另查物体变换原点的误差。可用边界余量用于判断目标投影是否落在桌面内，不是机械臂可达性结论。\n"
    )
    detail = []
    for v in traces:
        if v["group"] not in ("absolute_metric", "relative_metric"):
            continue
        r = v["new"]
        c = r["facts"]
        foot = r["footprint"]

        def addr(k, footprint=foot):
            return ", ".join(f"{u * 1000:.1f}" for u in footprint[k]) if k in footprint else "—"

        trace = " ".join(
            link(call["evidence"], "C+D" if call["stage"] == "context_decomposition" else "U")
            for call in r["calls"]
            if "evidence" in call and call["stage"] != "decision_router"
        )
        detail.append(
            (
                link(r["evidence"], v["id"]),
                v["text"],
                addr("requested_xy_m"),
                addr("actual_xy_m"),
                c.get("center_error_mm", "—"),
                c.get("origin_error_mm", "—"),
                foot.get("margin_mm", "—"),
                ", ".join(r["errors"]) or "通过",
                trace,
            )
        )
    table(
        [
            "编号",
            "用户原句",
            "目标 XY 毫米",
            "实测 XY 毫米",
            "中心或中心距误差",
            "原点误差",
            "边界余量",
            "整条任务",
            "响应",
        ],
        detail,
    )
    emit("## 新增 30 条干扰的完整流程回执\n")
    emit("正式指标只要求单步快路不能接手。以下按实际回执补查完整流程，不把回退本身认作指令全部成功。\n")
    table(
        ["编号", "输入", "新版入口", "完整流程状态", "临时发布次数", "新版答复"],
        [
            (
                link(x["new"]["proof"], x["id"]),
                x["text"],
                x["new"]["lane"],
                x["new"]["status"],
                x["new"]["published"],
                x["new"].get("response") or "—",
            )
            for x in data["fresh"]
            if x["group"] == "guards"
        ],
    )
    emit("## 双轮会话专项\n")
    emit(
        "每组连续提交两轮，核对预期状态、临时回执、取消与会话连续性。两轮耗时相加，不包括人工输入等待与重启时间。下表时间单位为毫秒。\n"
    )
    names = {
        "focus": "指代",
        "restart": "重启恢复",
        "revise": "修订",
        "clarify": "澄清补充",
        "cancel": "取消",
        "fresh": "显式新任务",
        "missing": "失败后换目标",
        "append": "追加",
        "all": "总计",
    }
    table(
        ["内容", "状态正确", "第一轮均值", "第二轮均值", "两轮平均总耗时", "失败组"],
        [
            (
                names[group],
                both(g, lambda r: ratio(r["correct"], r["n"])),
                *[
                    both(g, lambda r, k=phase: duration(r[k]))
                    for phase in ("first", "second", "elapsed")
                ],
                both(g, lambda r: "、".join(r["failures"]) or "无"),
            )
            for group, g in other["memory_by_group"].items()
        ],
    )
    emit("## 事务与执行边界\n")
    table(
        ["版本", "请求", "重复请求核验", "临时提交", "执行机械臂", "回执或状态差异"],
        [
            (
                label,
                v["total"]["turns"],
                v["total"]["duplicate_checks"],
                v["total"]["commits"],
                v["total"]["executed"],
                sum(len(s["issues"]) for k, s in v.items() if k != "total"),
            )
            for t, label in [("old", "原版"), ("new", "新版")]
            for v in [other["receipts"][t]]
        ],
    )
    emit(
        "逐次核对最终 sceneDigest、版本、事务号、会话、临时场景的公开副本和同请求重放结果。复合指令可暂存多步，发布计一次。\n"
    )
    (ROOT / "benchmarks.md").write_text("\n".join(out), encoding="utf-8")


if __name__ == "__main__":
    make()
