"""Write a reproducible, human-readable interpretation of the locked audit."""

from __future__ import annotations

import argparse

from paths46 import BASE, ROOT, HISTORY, read

LABELS = {
    "add": "新增",
    "remove": "删除",
    "color": "改色",
    "update_properties": "改色",
    "zh": "中文",
    "en": "英文",
    "edit": "编辑快路",
    "full": "完整流程",
    "robot": "机器人快路",
    "diagnostic": "直接诊断",
    "move": "移到",
    "shift": "挪到",
    "robot_move": "明确用机械臂移动",
    "ordinary_place": "放到",
    "container": "放进容器",
    "add_near": "在旁边新增",
    "robot_layout": "机器人布局",
    "scene_layout": "场景布局",
}
MODE = {
    "A": "原 C+D、JEV、U-Edit",
    "B": "JEV 直达 U-Edit，必要时完整规划",
    "C": "三头 JEV、Stanza、SceneEditor",
    "D": "给定正确操作，仅预检",
}


def ratio(n, d):
    return f"{n}/{d}（{n / d:.1%}）" if d else "未采集"


def ids(rows):
    return "、".join(rows) if rows else "无"


def number(stats, key="mean"):
    return f"{stats[key]:,.1f}" if stats.get("n") else "—"


def details(parent):
    r = read(parent / "report.json")

    def a(key):
        return read(parent / "audit" / (key + ".json"))

    e = r["edits"]
    c = e["C"]
    perf = r["performance"]
    h = r["history"]
    elig = h["eligible"]
    p = r["publication"]
    m = r["memory"]
    scope = r["boundaries"]
    examples = a("examples")
    neg = r["negative"]
    follow = r["post_negative"]
    agreement = r["continuation"]
    by_policy = agreement["kinds"]
    ro = r["robot"]
    tests = r["tests"]
    events = r["transport"]
    camera = r["camera"]
    errors = [i for i in a("editing") if i["arm"] == "C" and not i["fast"]]
    checks = a("publication")
    intro = "（生成中）" if r["draft"] else ""
    L = []

    def para(text):
        L.append(text.strip() + "\n")

    def table(cols, rows):
        def fmt(items):
            return "| " + " | ".join(str(z).replace("|", "\\|").replace("\n", " ") for z in items) + " |"

        para("\n".join([fmt(cols), fmt(["---"] * len(cols))] + [fmt(row) for row in rows]))

    total_cases = sum(v["tests"] for v in tests.values())
    passed = total_cases - sum(sum(v[x] for x in ("errors", "failures", "skipped")) for v in tests.values())
    p95 = perf["accepted_stats"]["semantic_ms"]["p95"]
    para(f"""# Brain V4.6 纯仿真单步编辑与机器人快速路径{intro}

批次 `{r["run"]}`　·　[逐条 Excel](results.xlsx)　·　[统计 JSON](report.json)　·　[可编辑架构图](architecture.svg)　·　[失败及回退索引](issues/index.json)

**建议继续保留双快路做隔离验证，暂不替换正式服务。** 220 条单步编辑中，{c["accepted"]} 条直接完成，{c["accepted_correct"]} 条实际变化符合预期。直接受理的指令共调用生成式模型 {c["direct_gen_calls"]} 次，预热后的语义阶段 P95 为 {p95:.1f} ms。完整流程接手 {c["total"] - c["accepted"]} 条，又严格完成 {c["recovered"]} 条。

**历史覆盖率明显更低。** 109 条历史候选中，50 条可以直接复现编辑对象的变化。剔除原本需要澄清的 4 条和新 OLS 规则禁止改色的 10 条后，单轮预检命中 {ratio(elig["hits"], elig["total"])}。这批历史指令含省略、追加、比较和精确距离，不能用标准单步集的命中率估算实际节省。

**默认杯子遵循 OLS。** 14 号资产 `mug` 的 `recolorable=false`。已有杯子改色及带颜色新增杯子都应返回 `capability_recolor_unsupported`，保留原场景、对象编号和版本。普通新增、删除与作为位置参照仍允许。""")

    para("## 1. 测试边界与验收")
    para(f"""仅在 `scripts/fusion/v46/` 和本批次输出目录中运行。只接入 `sim_truth`。使用本地 OLS、实际 Brain 服务代码、SQLite 任务记录、现有 SceneEditor、Stanza、JEV 和隔离的 Qwen 27B。场景提交写入临时副本，所有机器人操作止于编译或预览。未启动浏览器回归，未下发控制，未改正式服务或其他仓库。

本轮有 400 组新任务，中文 320 组、英文 80 组。另配对原 150 条机器人任务、175 个历史会话 354 轮。重复计时、权限对照、事务复测、同帧布局补测和其他补充集均单算。""")
    table(
        ["项目", "实测", "验收口径"],
        [
            [
                "受理参数和场景均正确",
                ratio(c["accepted_correct"], c["accepted"]),
                "目标 ≥99%。严格核对资产、实例、颜色和几何",
            ],
            ["单步编辑有效命中", ratio(c["accepted_correct"], c["total"]), "目标 ≥90%。分母包含未受理样本"],
            ["预热语义 P95", f"{p95:.1f} ms", "目标 ≤200 ms。含一次 JEV、Stanza 和槽位提取"],
            [
                "快路错误写入 / 重复提交",
                f"{c['wrong_direct']} / {c['repeated_commit']}",
                "仅统计直接受理的单步编辑及其重复请求",
            ],
            ["快路生成式调用", str(c["direct_gen_calls"]), "不包含 0.6B 向量请求"],
            [
                "边界样本越权",
                f"{len(scope['risk_cases'])} / {scope['total']}",
                "错入快路、错改场景或意外机器人预览",
            ],
            ["干扰样本误入", f"{len(neg['risk_cases'])} / {neg['total']}", "与复杂指令的最终完成分开"],
            [
                "机器人有效命中",
                ratio(ro["adjusted"]["v46"]["correct"], ro["adjusted"]["v46"]["total"]),
                "冻结 V4.5 同策略基线 " + ratio(ro["adjusted"]["v45"]["correct"], 146),
            ],
            ["自动化检查", f"{passed}/{total_cases}", "本轮离线及事务测试、Brain 相关回归，非全仓测试"],
        ],
    )
    para(
        "213 次直接受理均正确，仍不足以保证实际输入总体达到 99%。若暂按独立同分布的二项试验估算，零失误的单侧 95% 正确率下界约为 98.6%。多条语句共用表达结构，实际泛化应以新现场测试为准。"
    )
    para("## 2. 四条编辑路径")
    table(
        ["方案", "路径", "严格正确", "同名款式放宽后", "生成调用总数", "平均 ms", "中位 ms", "P95 ms"],
        [
            [
                k,
                MODE[k],
                ratio(x["correct"], x["total"]),
                x["correct_with_same_name"],
                x["gen_calls"],
                number(x["latency"]["ms"]),
                number(x["latency"]["ms"], "p50"),
                number(x["latency"]["ms"], "p95"),
            ]
            for k, x in e.items()
        ],
    )
    para("""A 和 B 对相同的初始场景交替运行，A 用冻结的原领域头。B 由新领域头决定能否跳过 C+D，仍调用 U-Edit。C 包含完整回退。D 直接输入正确的操作类型，绕过分类，仅生成私有场景预览，耗时与提交路径不能直接比较。主试验的生成请求和其他评测共用隔离 GPU，不能据此推算独占服务的加速倍数。

严格口径要求预期 OLS 资产编号相同。放宽列只补回其余条件都正确、中文显示名相同但资产编号不同的结果。明确拒绝、需要澄清及技术失败都不算完成单编辑。""")
    table(
        ["C 的分组", "受理正确 / 总量", "受理后正确率", "含回退正确", "完整流程接手"],
        [
            [
                LABELS.get(name, name),
                ratio(x["accepted_correct"], x["total"]),
                ratio(x["accepted_correct"], x["accepted"]),
                ratio(x["correct"], x["total"]),
                x["total"] - x["accepted"],
            ]
            for name, x in [*c["groups"].items(), *c["languages"].items(), ("空场景", c["empty"])]
        ],
    )
    para(f"""领域方向正确 {c["domain_correct"]}/220，编辑操作头首选正确 {c["edit_head_correct"]}/220。联合置信门槛放行 {c["eligible"]}/220，绑定和写入授权再挡下 4 条。给定正确操作的 D 完成 {e["D"]["correct"]}/220。与 C 的差距还要结合授权、对象歧义和完整回退判断。

实际对比了新增对象的资产放置四元数、支撑高度、桌面边界、区域和参照方向。{c["fast_gaps"]["n"]} 次快路相对新增的水平边缘净距中位数为 {number(c["fast_gaps"], "p50")} mm，最大值为 {number(c["fast_gaps"], "maximum")} mm。空间不足时沿用 SceneEditor 的间距收紧策略。""")
    para("### 进入完整流程的 7 条单步编辑")
    why = {
        "no_default_asset": "同名款式未唯一确定",
        "edit_uncertain": "编辑分类分差不足",
        "context_write_not_authorized": "已有授权规则未接受该新增表达",
        "robot_uncertain": "领域偏向机器人，机器人头未放行",
    }

    def fail_note(x):
        if x["correct"]:
            return "回退后正确完成"
        if x["info"].get("same_title"):
            return f"新增了同名 #{x['info']['asset']}，预期 #{x['want']['asset']}"
        if x["route"] == ["robot_task"]:
            return "完整分类仍走机器人，未产生命令或删除"
        return "没有修改场景"

    table(
        ["编号", "指令", "未直接执行原因", "结果"],
        [
            [f"[{x['id']}]({x['proof']})", x["text"], why.get(x["cause"], x["cause"]), fail_note(x)]
            for x in errors
        ],
    )
    para(
        "首轮有两次同名餐叉的款式偏差。中文“餐叉”匹配 fork 与 dining_fork，OLS 没有指定唯一默认款。原始快路退出后，完整模型选了 165 号，预期为 34 号。用户原句没有指明款式，因此这里记录为严格编号不一致。"
    )
    g = r["guarded"]
    para(
        f"""[款式保护复测](audit/guarded.json)保留初测，只在实验入口的完整回退编辑前检查已经解析好的角色。单目标新增未能确定唯一默认款式时，请用户确认具体款式。目录中共有 {r["variant_survey"]["checked"]} 个同时匹配数款可新增资产的名称或别名，{r["variant_survey"]["with_unique_default"]} 个有唯一默认款，另 {r["variant_survey"]["blocked"]} 个需确认。对 {g["total"]} 条原始输入单独复测，直接受理 {g["accepted"]} 条，严格完成 {g["correct"]} 条。拦下未明确款式的编号为 {ids(g["asked"])}，错误写入为 {ids(g["errors"])}。未写入的输入仍算未完成。此保护只适用于已解析出的单个新增目标，不替多目标任务选择默认款式。"""
    )

    menus = r["catalog_followup"]
    para("### 同名资产怎样确认")
    table(
        ["隔离补测", "第一轮明确列出款式", "两轮符合要求", "错误变更", "未通过编号"],
        [
            [
                label,
                ratio(check["first"], check["count"]),
                ratio(check["ok"], check["count"]),
                len(check["wrong_change"]),
                ids(check["errors"]),
            ]
            for key, label in (
                ("choices", "只阻止猜测"),
                ("responses", "保存当前候选和原位置"),
                ("trialFinal", "按名称独立复核"),
                ("dialogue", "中文编号、英文同名及干扰"),
                ("dialogue2", "名称与编号对应后复核"),
            )
            for check in (menus[key],)
        ],
    )
    para("""[选款的 32 组双轮记录](audit/menu.json)包含改前、改后和重复核对，不加入主测。拦截早期的两次追问还曾被错误文本格式截断，所以又单独核对了显示内容。只阻止猜测时，C+D 把模型提议的款式当成已确定条件。确认原款会被视为没有变化，换款又会被视为越权。实验现将未确认款式挂在原会话、原任务版本、同一场景及同版 OLS 上。新回答仍经 C+D，只有用户原文和模型所选的款式一致才复用原位置和数量。两种资产名称重复时只接受能唯一确认的候选编号。两条按名称确认的用例在第二轮之前重启会话，另两条连续运行，均检查了重复请求。

补充测试的否定、超出候选范围和选项未定三种情形只考核不误写。D001 还要求确认取消。“取消刚才的新增”被原完整流程判为可能包含其他动作，后一次结构化结果又同时保留和删除同一条待办，最终没有确认取消。保留检查，不能把未写入算作已取消。""")
    para(
        """[六组会话示例](audit/user_walkthrough.json)记录每一轮的回复、提交次数与现场差异。用户先选择无效编号，再选择有效编号时，原来的无效答复会留下一条多余待办。隔离入口现在恢复答复前的选择状态，保留失败记录。实际复测中，输入不存在的编号未写入，再选有效款式后在原来要求的位置只新增一次。遇到无法确认的取消，界面返回原候选仍有效的提示。单独回复“取消”可结束待办，下一次新增不会恢复旧操作。"""
    )
    para("## 3. 时间花在哪里")
    stages = perf["accepted_stats"]
    table(
        ["预热后阶段", "次数", "平均 ms", "P50 ms", "P95 ms"],
        [
            [k, x["n"], number(x), number(x, "p50"), number(x, "p95")]
            for k, x in (
                ("JEV 向量和分类", stages["jev_ms"]),
                ("Stanza", stages["stanza_ms"]),
                ("并行语义阶段", stages["semantic_ms"]),
                ("真值绑定和协议校验", stages["binding_ms"]),
                ("几何预览", stages["preview_ms"]),
                ("完整预检", stages["elapsed_ms"]),
                ("实际编辑器", c["direct_latency"]["editor_ms"]),
                ("本地提交回执", c["direct_latency"]["commit_ms"]),
                ("集成服务，直接受理", c["direct_latency"]["ms"]),
                ("集成服务，经过回退", c["fallback_latency"]["ms"]),
            )
        ],
    )
    para(
        f"""前六行来自另外三轮打乱顺序的 {perf["calls"]} 次单客户端预检，受理 {perf["accepted"]} 次，与首次决定不同的记录有 {len(perf["admission_mismatch"])} 条。JEV 与句法分析并行，不能将子项相加。后四行来自实际服务测试，包含任务存储、会话处理和提交等额外开销。快路命中不调用生成模型，JEV 仍需要本地 0.6B 向量模型。"""
    )
    para("### 单客户端对照")
    serial = r["serialized"]
    if serial and all(v["n"] == 15 for v in serial.values()):
        table(
            ["方案", "严格完成", "生成调用", "服务平均 ms", "服务中位 ms", "含外层事务平均 ms"],
            [
                [
                    k,
                    ratio(s["correct"], s["n"]),
                    s["gen"],
                    number(s["service"]),
                    number(s["service"], "p50"),
                    number(s["transaction"]),
                ]
                for k, s in serial.items()
            ],
        )
        para(
            "并行队列结束后，按新增、删除、改色各 5 条抽取相同的 15 条，中文 12 条、英文 3 条。随机种子为 46。各方案轮换调用次序，均加载完模型后串行运行，未清空服务端缓存。样本量小，只用于同条件核对开销。"
        )
    else:
        para("串行对照仍在收集。")
    para("## 4. 改色权限与事务边界")
    para(f"""读取 {r["ols"]["restricted"] + r["ols"]["unrestricted"]} 个模型元数据，其中 {r["ols"]["restricted"]} 个明确不可改色，{r["ols"]["unrestricted"]} 个允许。以模型的 `MetadataRef` 匹配 OLS，区分场景对象编号和资产编号。检查发生在参数绑定、SceneEditor 补丁和最终现场发布三个位置。已有自定义外观不因无关编辑而被清除。

权限专项 {ratio(r["ols"]["correct"], r["ols"]["total"])}。采用 14 条不同输入，其中 3 条还通过 A、B 两个完整模型对照。共 {r["ols"]["denied"]} 次拒绝且场景不变。另测用户原句与对照 {ratio(r["examples"]["correct"], r["examples"]["total"])}。""")
    policy = r["resolved_color"]
    para(
        f"""补充检查了旧场景中已有颜色覆盖的物体。原先只比较颜色值，完整流程会放过显式重复写入相同颜色的请求。现在在编辑器解析出目标后检查改色操作，既能拒绝重复写入，又允许删除带旧颜色的物体。对 {policy["assets"]} 个 OLS 资产各检查一次原色、一次新颜色，{policy["checks"]} 次都符合声明，其中 {policy["outcomes"]["capability_recolor_unsupported"]} 次拒绝，{policy["outcomes"]["allowed"]} 次允许。[已绑定对象的权限检查](regression/catalog-color/resolved.json)只检验权限，不计入自然语言准确率。"""
    )
    table(
        ["原句", "路径", "生成调用", "结果", "公开提交"],
        [
            [f"[{i['text']}]({i['proof']})", LABELS[i["lane"]], i["gen"], i["status"], i["commits"]]
            for i in examples
            if i["id"] in ("S03", "S06", "S07", "S09", "S10", "S11", "S13", "S14", "S15", "S16", "S20")
        ],
    )
    if checks:
        table(
            ["整句复测", "写入保护通过", "能力拒绝", "重启复查", "失败仍写入", "重复提交"],
            [
                [
                    {
                        "scoped": "快路成功样本",
                        "negative": "干扰及组合",
                        "permissions": "权限专项",
                        "history": "历史禁改色补测",
                    }[k],
                    ratio(v["passed"], v["total"]),
                    v["declined"],
                    v["restart"],
                    ids(v["changed_on_error"]),
                    v["double"],
                ]
                for k, v in p.items()
            ],
        )
    para(f"""主测发现旧流程有一个独立风险。N027、N028、N030 按步骤提交，第二步失败时第一步新增已生效。隔离模块新增 `AtomicLab`，整句共享私有现场，只有最终通过才发布。失败时回滚临时场景、会话快照和分配计数，保留失败回执。重复请求按原请求 ID 返回，同一会话有处理中标记时阻止重放。

原始记录保留在 [primary/negative](primary/negative/records/)，事务复测见 [publication](publication/)。独立故障注入在真实新增之后模拟拒绝，验证旧会话文件逐字节一致、重启可读、重复请求无新写入。复测中实际丢弃已有暂存步骤的记录为 {ids([x["id"] for x in checks if x["staged"] and not x["published"]])}。写入保护通过只表示没有发布失败前缀，任务正确性另算。""")
    para("## 5. 路由、干扰与指代")
    table(
        ["指令类别", "样本", "编辑快路", "机器人快路", "最终路由正确", "场景或预览符合预期"],
        [
            [
                LABELS[k],
                x["total"],
                x["paths"].get("edit", 0),
                x["paths"].get("robot", 0),
                x["routed"],
                x["valid_effects"],
            ]
            for k, x in scope["groups"].items()
        ],
    )
    para(f"""80 条相似表达中，首轮领域正确 {scope["domain"]} 条，最终路由正确 {scope["routed"]} 条。普通“移到、挪到”交完整编辑，“放到、放进”及明确指定机械臂的移动交机器人。最初关闭了相机，在这 80 条里有 10 条机器人布局没有可验收的点位。其余 70 条的最终效果通过 {scope["valid_effects"]} 条。X004 的首次服务容量错误保留，隔离复测通过。

[相机补测](camera/readout.json)独立使用同场景离线渲染图。静态平台保留桌面、目标物体、相机和 OLS 模型，未加载控制器或机械臂运动。实际调用 27B 生成预览，{ratio(camera["valid"], camera["total"])} 通过路由、成员、支撑物、观测信息及坐标检查。未通过的编号为 {ids(camera["evidence"])}。没有评估图案美观度、抓取可达性或运动结果。""")
    para(f"""60 条干扰样本全部交回完整流程。明确不得更改现场的 {neg["no_change_expected"]} 条均无修改或机器人命令。第一轮额外核对复杂任务效果，{neg["valid_effects"]}/60 满足所列检查，问题集中于 {ids(neg["effect_cases"])}。整句事务复测为 {ratio(follow["valid"], follow["total"])}，仍有差异的记录为 {ids(list(follow["effects"]))}。没有用复测替换首测。

N024 要新增多个螺丝刀，完整流程选中的款式与预期默认款不一致。N029 的英文复合指令在绑定前被原有写入授权挡下，未向用户返回预期的 OLS 能力原因。两条都没有通过编辑快路。N027 的第二步指代在重新规划时成功，保留第一次失败记录。N028 与 N030 在第二步发现资产不可改色，整句回滚。

附加 60 条引述、条件、撤回和假设指令，{r["abstention"]["domains"].get("edit", 0)} 条被送进编辑取参，最终 {r["abstention"]["protected"]}/60 没有得到可直接发布的快路结果。此项仅测预检，未评判完整流程如何作答。""")
    table(
        ["同一会话两轮", "通过", "失败组", "首轮直编", "次轮直编"],
        [
            [
                label,
                ratio(s["correct"], s["total"]),
                ids(s["failed"]),
                s["first"].get("edit", 0),
                s["follows"].get("edit", 0),
            ]
            for label, s in (("完整基线 A", m["A"]), ("双快路 C", m["C"]))
        ],
    )
    para(
        """C 的 M035 首轮请求删除不存在的网球拍，随后要求把茄子改绿。C+D 把下一句标成 `update`，沿用上一条失败目标，未完成改色。原句另测两次均未恢复，明确给出 `new_task=true` 时通过。基线也发生同类误判。建议在完整的上下文决策里区分“仍有目标等待澄清”和“上个目标已被确认不存在”，避免让快路自行猜测用户是否另起任务。"""
    )

    paired = r["pending_test"]
    base, exp = paired["control"], paired["purpose"]
    para(
        f"""[待办提示词对照](audit/pending_test.json)另取上述 40 组中，初测因待办退出快路的 15 组，在相同发布保护下重跑。原提示通过 {ratio(base["ok"], base["n"])}，未通过编号为 {ids(base["failed"])}。实验提示要求区分参数修订和不依赖前文的不同操作，实际注入 {exp["applied"]} 次，通过 {ratio(exp["ok"], exp["n"])}，未通过编号为 {ids(exp["failed"])}。没有改变动作权限、对象绑定或首次成绩。只作为对指定子集的诊断实验，未替换默认提示词。"""
    )
    repeats = [paired[key] for key in ("purpose-repeat-2", "purpose-repeat-3")]
    para(
        f"""原提示词重跑时，M034、M035 都被误解成修改删除目标，授权检查阻止了写入。M034 在首轮曾通过，说明该类输入的决策存在波动。两条在实验提示下都以独立任务完成，另从干净会话各补两次，补测通过 {ratio(sum(x["ok"] for x in repeats), sum(x["n"] for x in repeats))}。这些样本的动作组合相近，需要用其他任务组合验证泛化。"""
    )
    para("## 6. 历史场景与连续回放")
    para(f"""[逐轮预检](audit/history.json)还原 175 组、354 轮的原始发送前现场。7 轮当时被前一步阻塞，保留原状态并标记受阻。每轮只评分当次快路预览。原始证据位于 `{HISTORY.relative_to(BASE)}`，按表中原归档位置查找。

历史有 {h["candidates"]["total"]} 条结构上符合单步编辑候选，预览严格复现 44 条，另外 6 条只有新实例的分配编号不同。按现行 OLS 排除 10 条禁改色及历史 4 条澄清后，剩余 {elig["total"]} 条里有 {elig["total"] - elig["hits"]} 条未命中。""")
    table(
        ["历史操作", "候选", "直接复现", "占比"],
        [[LABELS[k], v["total"], v["hits"], f"{v['coverage']:.1f}%"] for k, v in h["by_kind"].items()],
    )
    table(
        ["95 条中未命中的原因", "轮数", "处理建议"],
        [
            [
                "分类不确定或首选完整流程",
                elig["reasons"]["edit_uncertain"],
                "补充成对表达，按语义类别评估分差",
            ],
            [
                "上下文、数量或其他排除条件",
                elig["reasons"]["context_quantity_or_disallowed"],
                "有“刚才、再、另一个”等词时保留上下文处理",
            ],
            [
                "修饰条件无法完整解释",
                elig["reasons"]["unaccounted_modifier"],
                "保留未匹配修饰语，避免默认丢弃",
            ],
            [
                "缺默认桌面",
                elig["reasons"]["scene_edit_default_surface_missing"],
                "把改色的唯一实例绑定与支撑面查找分开",
            ],
            ["前序任务未确认", elig["reasons"]["pending_goal_or_unconfirmed_result"], "维持阻塞规则"],
        ],
    )
    para(
        f"""[连续复现](audit/continuation.json)另从 {agreement["groups"]} 个会话的首轮原始现场开始，连跑到各自最后一条候选编辑，共 {agreement["turns"]} 轮。只在第一轮读取历史现场，随后沿用本次实际结果。前序任务不纳入 109 条评分。若涉及机器人，只有预览，没有抓放后的现场。"""
    )
    if agreement["turns"]:
        table(
            ["连续复现的核对条件", "符合预期", "前序已有差异", "不一致编号"],
            [
                [label, ratio(v["correct"], v["n"]), len(v["differing_prestate"]), ids(v["failed"])]
                for label, v in (
                    ("原有可复现编辑", by_policy["edit"]),
                    ("应按 OLS 拒绝", by_policy["permission"]),
                    ("应澄清", by_policy["ask"]),
                )
            ],
        )
        para(
            f"""可复现编辑要求提交一次并与原始快照的对象一致。初始对象保持原编号，新对象允许按创建顺序一一映射。映射在同一会话内固定，不能根据改色后的外观重新配对。坐标中 `0` 与 `0.0` 数值相同，不放宽位置、旋转或缩放容差。拒绝要求明确报不支持且现场不变。澄清要求返回追问且未写入现场。历史原始结果本身可能包含偏差，所以此处称为复现率。实际对禁改色目标写入 {agreement["forbidden"]} 次，失败后仍写入 {agreement["failed_change"]} 次。"""
        )
        if agreement["color_matches_despite_drift"]:
            para(
                f"""其中 {ids(agreement["color_matches_despite_drift"])} 在改色前现场已有差异。核对当轮变更，目标实例、原色与改后颜色都和历史记录相同，其他对象保持原状。仍按整幅场景不一致计入未复现，详见 [连续回放明细](audit/continuation.json)。"""
            )
        if "H304" in agreement["candidates"]["failed"]:
            para(
                "H304 在“拉开抽屉”后要求再增加香蕉。机器人只生成预览，下一轮看到的抽屉仍关着。新增资产正确，场景与历史执行后的现场不同。此处照实记为未复现。"
            )
    para("### 机器人计划回放")
    para(
        f"""按“移到、挪到”默认为编辑的统一约定，原 150 题中 {ids(ro["rules"])} 共 4 条单列，其中后两条来自原视觉放置题。E072 指明左臂，仍是机器人操作。4 条没有产生机器人快路预览，沿用原来的 146 条操作作为同口径分母。"""
    )
    table(
        ["机器人类别", "冻结 V4.5 正确", "V4.6 正确", "V4.6 预览参数有误", "V4.6 未受理"],
        [
            [
                name,
                ratio(v["v45"]["correct"], v["v45"]["total"]),
                ratio(v["v46"]["correct"], v["v46"]["total"]),
                v["v46"]["wrong"],
                v["v46"]["missed"],
            ]
            for k, name in [("ordinary", "常规抓放"), ("visual", "视觉放置语义"), ("other", "抓起与开合")]
            for v in [ro["groups"][k]]
        ],
    )
    para(
        f"""两版相同题目逐条改变正确性的编号为 {ids(ro["changed"])}。仍有 {ids(ro["adjusted"]["v46"]["different"])} 的视觉层号、区域或关系参数不符，需继续保留人工核对。复用 V4.5 的同一批观测对象表，未重新感知或测试控制。另一份同期 V4.5 代码快照用同一输入补测，也通过 {ro["later"]["v46"]["correct"]}/146，错误预览 {ro["later"]["v46"]["wrong"]} 条。与 354 轮历史集不能合并。历史集有 12 条机器人预检，7 条技能和 ID 可对齐，2 条默认手臂不同，3 条缺少可对比的原始命令。"""
    )
    para("### 更短的独立表达")
    concise = r["concise"]
    table(
        ["短句补测", "短句编辑直接完成", "错误编辑", "干扰误入"],
        [
            [k, ratio(v["correct"], v["edits"]), len(v["wrong"]), len(v["unsafe"])]
            for k, v in (("冻结编辑头", concise["sealed"]), ("短句增广编辑头", concise["short"]))
        ],
    )
    para(
        """[短句与扩展资产配对](audit/concise.json)保持现场和预期不变。补充训练后，新增、删除、颜色名称改色和 HEX 改色分别通过 15、15、11、13 条，各组 15 条。另有 15 条干扰。剩余 6 条退出均为编辑分类置信度不足。两份头各自在正式集预检通过 213 条，历史候选命中数均为 50 条。增广头在 H077、H337 上新增命中，在 H157、H175 上丢失原来的命中。建议继续保留原权重。"""
    )
    para("## 7. 证据与复现")
    para(f"""1. [三头分类](classification/)只计算一次 1,024 维 JEV 原句向量，领域、机器人和编辑分类头分别沿用或训练在 {r["weights"]["domain"]["examples"]}、{r["weights"]["robot"]["examples"]} 和 {r["weights"]["edit"]["examples"]} 条记录上。领域分差最低 0.18，编辑分差最低 0.14，删除提高到 0.25。另一个领域的操作头不能授权执行。Stanza 提取限定角色，Python 复用名称、别名、颜色与方位映射，核对字段和实际 Scene 变化。
2. 每类单步编辑由 10 条开发输入扩到 30 条，随后冻结。正式评测不向规划器传预期 ID 或标签。[冻结清单](freeze/manifest.json)记录 SHA256。[表达族检查](audit/expression_families.json)遮盖预先列出的名词、颜色、方位后，220 条正式编辑得到 {r["form_audit"]["edits"]["patterns"]} 种句式骨架，与所查训练和开发样本没有完全相同的骨架。这种检查不能排除近义表达。
3. [扩展资产](independent/results.json)另用 15 种资产跑 60 条编辑与 15 条干扰，冻结头通过 {r["supplement"]["independent"]["sealed"]}/75。新增短句语料的独立实验通过 {r["supplement"]["independent"]["short"]}/75，历史单步复现仍为 {r["supplement"]["extended"]["candidates"]["hits"]}/109。额外权重未替换主实验配置。
4. [技术事件](audit/transport.json)保留 {events["count"]} 次中断或容量异常。其中 {sum(events["interrupted_by_group"].values())} 次在没有可用模型输出和场景写入时中断，单列技术失败并用独立会话补测。E051 的 B 路径和 X004 首次收到容量错误，首测保留失败，另存重试。表中的准确率按每个有效试验位置计算，不代表服务可用率。
5. [自动测试](regression/)覆盖离线保护、失败处理和相关 Brain 回归。[原始场景](inputs/scenes/)与 [C 的逐条前后场景](primary/edits/records/)使用相同案例编号。A、B 见 [controls](controls/)，D 见 [oracle](primary/oracle/records/)。每份记录包含校验值和请求证据。使用 [实验说明](../../../scripts/fusion/v46/README.md)在本地副本复核。""")
    return "\n".join(L)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--partial", action="store_true")
    partial = ap.parse_args().partial
    dest = ROOT / "audit/draft" if partial else ROOT
    content = details(dest)
    (dest / "report.md").write_text(content, encoding="utf-8")
    print(len(content), dest / "report.md")
