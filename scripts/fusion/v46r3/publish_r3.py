"""Produce the local paired report from the signed run and manual review notes."""

from pathlib import Path
import sys

from paths46 import ROOT, read, save, digest
from lock_r3 import R3, checked

BOOK = Path("outputs") / ROOT.name / "results.xlsx"
A = R3 / "audit"
HERE = Path(__file__).resolve().parent
ARMS = ("old", "new")
CATEGORIES = {
    "previous": "原单步合计",
    "edits": "原单步专项",
    "fresh_regular": "上一轮普通编辑",
    "supplement": "上一轮口语",
    "fresh_move": "上一轮单目标移动",
    "fresh_point": "上一轮定量新增",
    "spoken": "新增口语",
    "spoken_move": "其中移动",
    "spoken_add": "其中新增",
    "spoken_update_properties": "其中改色",
    "spoken_remove": "其中删除",
    "all_moves": "两批独立移动合计",
    "contrast": "历史移动独立重放",
    "continuation": "连续会话中原可比编辑",
    "history": "固定历史现场",
    "history_move": "固定历史移动",
    "one_step": "原题与本轮口语合计",
    "spoken_zh": "中文口语",
    "spoken_en": "英文口语",
    "legacy_simple": "原有普通编辑合计",
    "without_move": "全部非移动单步",
    "robot": "机器人模块",
    "fresh_robot": "明确指定机器人移动",
    "robot.ordinary": "普通抓放",
    "robot.other": "抓起与机构开关",
    "robot.visual": "视觉放置",
    "spoken.move_absolute": "桌面区域移动",
    "spoken.move_relative": "相对参照物移动",
    "spoken.move_metric": "世界坐标移动",
    "spoken.translation": "按距离平移",
    "spoken.absolute_metric": "世界坐标新增",
    "spoken.absolute": "桌面区域新增",
    "spoken.relative": "相对参照物新增",
    "fresh.absolute_metric": "原世界坐标新增",
    "fresh.relative_metric": "原中心距新增",
}
TIMES = {
    "history": "历史预检",
    "fresh": "上轮普通",
    "old_motion": "上轮移动",
    "old_metric": "上轮定量新增",
    "edits": "单步专项",
    "supplement": "上轮口语",
    "robot": "同策略机器人",
    "spoken": "本轮口语",
    "contrast": "历史移动",
}


def ratio(x):
    return "—" if x is None else f"{x:.1%}"


def per(y):
    return f"{y['hits']}/{y['n']}（{ratio(y['hit_rate'])}）"


def clean(t):
    return str(t if t is not None else "—").replace("\n", " ").replace("|", "\\|")


def table(names, rows):
    return "\n".join(
        [
            "| " + " | ".join(names) + " |",
            "|" + "|".join(["---"] + ["---:"] * (len(names) - 1)) + "|",
            *["| " + " | ".join(map(clean, row)) + " |" for row in rows],
        ]
    )


def performance(info, keys):
    def row(k):
        comp = info[k]
        a, b = comp["old"], comp["new"]
        return [
            CATEGORIES[k],
            f"{a['calls']} → {b['calls']}",
            *[
                f"{a['total'][metric] / 1000:.3f} → {b['total'][metric] / 1000:.3f}"
                for metric in ("mean", "p50", "p95")
            ],
            ratio(1 - b["total"]["mean"] / a["total"]["mean"]),
        ]

    return table(
        ["同题样本", "生成调用", "平均秒数", "P50 秒", "P95 秒", "均值降幅"],
        [row(k) for k in keys if k in info],
    )


def accuracy(info, keys):
    def row(k):
        comp = info[k]
        a, b = comp["old"], comp["new"]
        return [
            CATEGORIES[k],
            per(a),
            per(b),
            f"{(b['hit_rate'] - a['hit_rate']) * 100:+.1f}",
            f"{ratio(a['accuracy'])} → {ratio(b['accuracy'])}",
            f"{a['correct']} → {b['correct']} / {b['n']}",
        ]

    return table(
        [
            "样本",
            "R2 快路命中",
            "R3 快路命中",
            "增减百分点",
            "受理正确率",
            "含回退正确数",
        ],
        [row(k) for k in keys if k in info],
    )


def incomplete(details):
    result = []
    for (name, title), items in details:
        for x in items:
            if x["new"]["hit"]:
                continue
            b = x["new"]
            result.append(
                [
                    title + " · " + x["id"],
                    x["text"],
                    b.get("evidence_block") or b.get("why") or b.get("status"),
                    "完成" if b["correct"] else b.get("status"),
                    "、".join(b.get("errors", [])) or "—",
                ]
            )
    if not result:
        return "这组没有快路未命中项。"
    return table(["来源", "输入", "退出原因", "最终状态", "未满足检查"], result)


def render(final=True):
    res = read(A / ("summary.json" if final else "draft-summary.json"))
    assert res["lock"] == checked()
    q = res["measures"]
    recheck = read(A / "recheck.json") if (A / "recheck.json").is_file() else {}
    finer = read(A / "specifics.json") if (A / "specifics.json").is_file() else {}
    medians = (
        read(A / "paired-warm.json")["metrics"]
        if (A / "paired-warm.json").is_file()
        else {}
    )
    datasets = {suite: read(A / (suite + ".json")) for suite in res["samples"]}
    notes_file = R3 / "review.json"
    notes = read(notes_file) if notes_file.exists() else {}
    if final:
        assert (ROOT / BOOK).is_file() and notes
    notes_for = lambda k: notes.get(k, "")
    out = []
    add = out.append
    add("# 纯仿真 Brain V4.6 R3 · 单目标移动与编辑快路")
    add(
        "R2 与 R3 在独立的纯仿真副本上比较，使用相同输入和初始场景。机器人任务只生成预览。"
    )
    add(
        f"[逐条 Excel]({BOOK}) · [统计 JSON](report.json) · [实验入口与复现说明](../../../scripts/fusion/v46r3/README.md)"
    )
    if "one_step" in q:
        trial = q["one_step"]
        a, b = trial["old"], trial["new"]
        add(
            f"**{b['n']} 条独立编辑中，快路正确完成数从 {a['hits']} 提高到 {b['hits']}，含回退的平均时间从 {a['total']['mean'] / 1000:.3f} 秒降到 {b['total']['mean'] / 1000:.3f} 秒。** "
            f"R3 直接受理 {b['accepted']} 条，错误 {b['wrong_direct']} 条。最终正确 {b['correct']}/{b['n']}。此前已经命中、本轮未命中的有 {len(trial['lost_hits'])} 条。"
        )
    add(notes_for("lead"))
    if recheck:
        add(
            f"首测按组交替运行 R2 和 R3。首测定位到两项对完整流程的误拦截，同名物体颜色角色混用，以及间距约束中把复合动词的字误当成容器属性。修正后保持分类器、输入、标签和预期答案不变，在独立目录重跑新版全部 {recheck['stats']['turns']} 轮。下文 R2 指首测基准，R3 指修正后整轮。两次新版成绩独立列在第 8 节，没有逐题择优。"
        )
    add("## 1. 修改与适用范围")
    add(
        "1. **一份向量，三项判别。** 原领域与机器人分类头保持原样。只对编辑分类头增加移动及新的中英文训练表达，把原属于完整流程的 160 条移动训练句重标。共 5,069 条训练样本。分类器决定操作，Python 消费这次选择，不增加独立的动作关键词投票。"
    )
    add(
        "2. **一次提取，跨路径使用。** 先匹配 OLS 资产名，再用 Stanza 依存与当前动作的槽位边界区分筛选色、目标色、方位、参照物和距离。未解析条件保留。回退到 C+D 后继续核对颜色、排除关系、空容器和位置证据。证据不足的写入在临时事务发布前撤销。"
    )
    add(
        "3. **单目标移动。** 沿用 SceneEditor 的相对移动与平移，覆盖桌面区域、相对参照物、指定方向距离及明确世界坐标。只接受能唯一绑定的独立实例，核对支撑、目标 ID、朝向、缩放、其他属性及旁观对象。普通“放到、放进”和指定机械臂的移动仍按机器人操作处理。"
    )
    add(
        "4. **定量新增。** 世界系 XY 以旋转后水平包围盒中心定位，Z 由支撑面决定。位置约束存于本轮执行上下文与证据记录中，未改变正式协议。轴、单位、参考系不完整或落点不可用时不把桌面中心当作默认成功。明确中心距、边缘净距和贴靠分别校验。"
    )
    add(
        "实际减少的是重复分类和跨路径重新取词。Python 中仍有角色组合、方位与单位标准化、授权及未解释片段检查。具体资产名称来自 OLS。训练、标注和判分代码与运行入口分开。"
    )
    add("## 2. 原题和独立口语")
    add(
        accuracy(
            q,
            [
                "previous",
                "edits",
                "fresh_regular",
                "supplement",
                "fresh_move",
                "fresh_point",
                "spoken",
                "one_step",
            ],
        )
    )
    add(
        "原题 480 条由原单步 220、上轮普通 160、上轮口语 40、移动 40、定量新增 20 组成。本轮 120 条是首版冻结后新编的中英文口语指令，覆盖 70 份初始场景。主表不混入 354 轮历史、上下文组、保护组、机器人或同题复测。"
    )
    add("**口语分项**")
    add(
        accuracy(
            q,
            [
                "spoken_move",
                "spoken.move_absolute",
                "spoken.move_relative",
                "spoken.translation",
                "spoken.move_metric",
                "spoken_add",
                "spoken.absolute",
                "spoken.relative",
                "spoken.absolute_metric",
                "spoken_update_properties",
                "spoken_remove",
                "spoken_zh",
                "spoken_en",
            ],
        )
    )
    if "without_move" in q:
        add("**去掉本轮新支持的移动后**")
        add(accuracy(q, ["legacy_simple", "without_move"]))
        add(
            "原有普通编辑为两批原单步题和上轮口语，共 420 条，排除之前未接入的移动和定量新增。全部非移动单步为本轮 600 条中的新增、删除与改色，包含定量新增。"
        )
    add(notes_for("spoken"))
    add(
        "命中率分母为该组全部输入，分子仅为直接完成且判对的请求。受理正确率只看快路受理项。最终正确包含经完整流程回退后成功的请求，正确拒绝和实际完成分开列出。口语中的操作和语言属两套交叉分组。"
    )
    if "one_step" in q:
        breakdown = []
        for k in ("previous", "spoken", "one_step", "all_moves"):
            for tag in ARMS:
                sample = q[k][tag]
                wrong_writes = sample["wrongly_published"]
                unresolved = sample["n"] - sample["correct"] - len(wrong_writes)
                assert unresolved >= 0
                breakdown.append(
                    [
                        CATEGORIES[k],
                        "R2" if tag == "old" else "R3",
                        sample["hits"],
                        sample["correct"] - sample["hits"],
                        unresolved,
                        len(wrong_writes),
                        "、".join(wrong_writes) or "—",
                    ]
                )
        add("**未完成和写入错误分开核算**")
        add(
            table(
                [
                    "样本",
                    "版本",
                    "快路正确",
                    "其余路径完成",
                    "无提交且未完成",
                    "已写入但未达标",
                    "写入后未达标的编号",
                ],
                breakdown,
            )
        )
        add(
            "以用户要求的效果、提交范围和版本共同判定。这里的写入只发生在实验副本。单目标移动已包含在前两批单步编辑里，不再加总。"
        )
    add("## 3. 单目标移动、坐标与间距")
    add(
        accuracy(
            q,
            ["all_moves", "contrast", "fresh.absolute_metric", "fresh.relative_metric"],
        )
    )
    add(
        performance(
            q, ["fresh_move", "spoken_move", "all_moves", "contrast", "fresh_point"]
        )
    )
    add(
        "历史移动从历史首帧分别重放，不承接原会话。两批独立移动为上轮 40 条加本轮口语移动 50 条。位置误差阈值为 2 mm，支撑高度阈值 1 mm。移动还必须保留其他物体、原对象的属性与姿态以及一次有效回执。"
    )
    add(notes_for("movement"))
    add("## 4. 真实历史与多轮会话")
    if "history" in q:
        add(
            f"固定历史现场逐条重放 175 组的 354 轮。原有 109 条编辑候选中按既有口径剔除 10 条 OLS 不可改色和 4 条原需澄清的记录，得到相同的 95 条可比编辑。原范围的快路从 {per(q['history']['old'])} 到 {per(q['history']['new'])}。另有 {per(q['history_move']['new'])} 条移动预检通过。这些预检直接与历史场景比对，不运行回退。"
        )
        add(
            "固定现场新增的四次命中包括按几何位置区分离参照物最近、最远的实例，带颜色的桌面居中新增及保留中心间距的相对新增。H119、H164、H167、H238、H244、H349 涉及指代、排除或待解目标。H188 仍含未完整解释的承接条件，交给 C+D。"
        )
    if "continuation" in q:
        add(accuracy(q, ["continuation"]))
        add(
            "连续历史只从各组初始场景开始，到最后一条编辑候选为止，共 77 组、136 轮。仍按原 95 条与整场归档比对。严格整场结果与局部修改范围分列，避免把前一轮的状态差异隐性抹掉。"
        )
    if "memory" in res:
        a, b = res["memory"]["old"], res["memory"]["new"]
        add(
            f"原有 40 组双轮对话，R2 与 R3 依次为 {a['correct']}/40、{b['correct']}/40。新增 10 组移动后指代分别为 {q['transitions']['old']['correct']}/10、{q['transitions']['new']['correct']}/10，其中 6 组在两次请求间恢复会话。"
        )
    add(notes_for("history"))
    add("## 5. 哪个环节带来了提升")
    rows = []
    for key, title in (
        ("history", "原 95 条"),
        ("edits", "原 220 条"),
        ("fresh", "原普通、移动和定量新增"),
        ("supplement", "上轮口语"),
        ("spoken", "本轮口语"),
        ("contrast", "历史移动"),
    ):
        if key in res["attribution"]:
            obj = res["attribution"][key]
            z = obj["totals"]
            rows.append(
                [
                    title,
                    *[
                        z[k]
                        for k in (
                            "old_old",
                            "new_old",
                            "old_new",
                            "new_new",
                            "new_fixed",
                        )
                    ],
                ]
            )
    add(
        table(
            ["样本", "R2", "只换分类头", "只换解析与编译", "R3", "R3 指定正确动作"],
            rows,
        )
    )
    add(
        "互换时复用相同分词、现场和已记录的分类决策。同路由使用实际结果，变化的路由仅核验独立预览。指定正确动作仍遵循会话资格和对象绑定。互换只用于定位原因，不计入正式成绩。"
    )
    add(notes_for("causes"))
    if finer:
        CATEGORIES.update(
            color_all="全部改色",
            color_short="短句改色",
            combined_add="多条件新增",
            relative_add="相对新增",
            region_add="指定区域新增",
            point_add="世界坐标新增",
        )
        focus = (
            "color_all",
            "color_short",
            "combined_add",
            "relative_add",
            "region_add",
            "point_add",
        )
        add("**有针对性的分项核验**")
        add(accuracy(finer["one_step"], focus))
        add(
            "短句统计按去除标点与空格后中文不超过 10 个字符、英文不超过 6 个词计算。多条件新增要求颜色、初始状态、位置和显式间距这四类条件中至少两类。分组仅按预期标注和长度统计，可重叠。"
        )
        add(notes_for("groups"))
    add("## 6. 耗时、复测与稳定性")
    add(
        performance(
            q,
            [
                "previous",
                "edits",
                "fresh_regular",
                "supplement",
                "spoken",
                "one_step",
                "without_move",
                "continuation",
            ],
        )
    )
    add(
        "主计时从请求进入临时 Brain 到返回处理结果，包含现场验证、绑定、几何、临时提交及完整流程回退。独立快照封装、幂等复核、浏览器和机械臂不在该计时内。统计 JSON 的 receipt 包含临时原子发布。P95 使用最近秩。首测两版按组交替串行执行，复验单独重跑 R3，并沿用同一份 R2 记录。两次都保留模型原有缓存。另做交替顺序的预热计时，避免只依赖顺序不同的单次耗时。"
    )
    if "one_step" in q:
        pairs = q["one_step"]["gain_pairs"]
        for title, k in (("两轮都命中的", "shared"), ("本轮转为快路的", "gained")):
            p = pairs[k]
            add(
                f"{title} {p['old']['n']} 条，平均从 {p['old']['mean'] / 1000:.3f} 秒到 {p['new']['mean'] / 1000:.3f} 秒。"
            )
    if "timing" in res:
        warm = []
        for key, record in res["timing"].items():
            values = []
            for tag in ARMS:
                a = record[tag]["accepted"]
                values.extend([a["semantic_ms"].get("p95"), a["wall_ms"].get("mean")])
            warm.append(
                [TIMES[key], record["count"], *values, len(record["new"]["drift"])]
            )
        add(
            table(
                [
                    "重复模块样本",
                    "条数",
                    "R2 语义 P95 ms",
                    "R2　预览平均 ms",
                    "R3 语义 P95 ms",
                    "R3 预览平均 ms",
                    "R3 三次不一致",
                ],
                warm,
            )
        )
        add(
            "预热后，863 条打乱顺序每版跑三次，共 5,178 次独立检测。表中机器人统计按同一策略去掉 4 条已归编辑的输入。此处只计快路受理项，语义阶段含向量、分词和槽位提取，预览时间还包含绑定与编译。单次向量与 Stanza 并行，耗时不能直接相加。重复测试不调用 27B。"
        )
    add(notes_for("speed"))
    if medians:
        vals = medians["robot"]
        before, after = [vals["both"][t]["wall_ms"] for t in ARMS]
        add(
            f"将每条指令三次预热后模块用时的中位数用于同题比较。两版均直接受理的 {vals['same_accepted']} 条机器人任务，平均预览用时从 {before['mean']:.1f} 到 {after['mean']:.1f} ms，P95 从 {before['p95']:.1f} 到 {after['p95']:.1f} ms。结果或路由有差异的 {len(vals['changes'])} 条。"
        )
    order_file = A / "robot-order.json"
    if order_file.is_file():
        balance = read(order_file)
        assert balance["lock"] == res["lock"]
        res["robot_order"] = balance
        add(
            f"**单独交换同题的先后顺序。** 三轮混合计时中，先测与后测的用时差别明显。"
            f"另将 {balance['eligible']} 条机器人输入逐题按 R2→R3 和 R3→R2 各测一遍，"
            f"共 {balance['calls']} 次。比较其中两版均受理的 {balance['shared']} 条，"
            f"每条在各版本中各先测、后测一次。相对原预览或决策有变化的共 {len(balance['changes'])} 条。"
            "这一组单列，不并入前三轮样本。[换序记录](round3/audit/robot-order.json)"
        )
        add(
            table(
                ["版本", "先测平均 ms", "后测平均 ms", "均衡平均 ms", "均衡 P95 ms"],
                [
                    [
                        tag,
                        *[measure[k]["wall_ms"]["mean"] for k in ("first", "second", "combined")],
                        measure["combined"]["wall_ms"]["p95"],
                    ]
                    for tag, measure in zip(("R2", "R3"), (balance["result"][v] for v in ARMS))
                ],
            )
        )
    add("## 7. 机器人快路与保护边界")
    robots = res["robot"]
    add(
        f"原机器人 150 条全部重跑，其中 E042、E083、E103、E119 沿用上一轮确定的位移约定，按编辑领域评估，未计入机器人分母。其余 {robots['valid']} 条的原有两个分类分数、受理、技能及参数新旧一致。{robots['equal_previews']} 份机器人预览逐一一致，{robots['archived']} 份历史机器人快路计划也没有变化。"
    )
    add(
        table(
            ["机器人预览", "R2 命中", "R3 命中", "R3 受理", "R3 受理正确率"],
            [
                [
                    CATEGORIES[k],
                    per(q[k]["old"]),
                    per(q[k]["new"]),
                    q[k]["new"]["accepted"],
                    ratio(q[k]["new"]["accuracy"]),
                ]
                for k in ("robot", "robot.ordinary", "robot.visual", "robot.other")
            ],
        )
    )
    add(
        "原有错误仍在。E101、E102、E105 是底层货架层位或关系错误，E114 是收纳筐后沿的关系与选点模式错误，E120 是砧板中央的关系错误。未把这 5 条算成正确。"
    )
    add(notes_for("safety"))
    if "ols" in q:
        checks = q["ols"]["new"]
        add(
            f"按本地 OLS 能力标记单独核对改色权限，R3 通过 {checks['correct']}/{checks['n']}。"
            "明确禁用改色的资产不会写入颜色覆盖。"
            "[逐项记录](round3/audit/ols.json)"
        )
    permutations = [
        read(p)["summary"] for p in sorted(A.glob("permuted-*.json"))
    ]
    if permutations:
        tested = sum(x["n"] for x in permutations)
        passed = sum(x["passed"] for x in permutations)
        add(
            f"另取需要绑定已有物体的快路样本，打乱桌面实例 ID 并倒置对象列表，"
            f"重做绑定和几何预览，通过 {passed}/{tested}。"
            "只复用同一条原句的操作类型与分词结果，检查目标和参照物能否随实例编号一起变化。"
            "这些复测不另计入独立指令数。[口语样本的编号映射](round3/audit/permuted-spoken.json)"
        )
    if res.get("tests"):
        suites = res["tests"]
        names = {
            "r3": "本轮专项",
            "revision": "R2 回归",
            "isolated": "原隔离模块",
            "related": "相关 Brain 用例",
        }
        ntests = sum(item["tests"] for item in suites.values())
        failed = sum(item["failures"] + item["errors"] for item in suites.values())
        skipped = sum(item["skipped"] for item in suites.values())
        refs = " · ".join(
            f"[{names[k]} {s['tests']} 项](regression/{k}.xml)"
            for k, s in suites.items()
        )
        add(
            f"相关自动测试 {ntests - failed - skipped}/{ntests} 通过，"
            f"失败或异常 {failed}，跳过 {skipped}。{refs}"
        )
    a, b = [res["transactions"]["totals"][t] for t in ARMS]
    add(
        f"共核对 {a['turns'] + b['turns']} 轮有效会话请求和同数量的幂等重放，机械臂执行 {a['executed'] + b['executed']} 次，快路生成式调用 {a['fast_generation_calls'] + b['fast_generation_calls']} 次。核验了会话连续性、场景摘要、回执、版本、拒绝后无残留和重复请求不再次写入。"
    )
    add(notes_for("tech"))
    if recheck:
        add("## 8. 首测和角色修正复测")

        def row(key):
            g = recheck["metrics"][key]
            first, updated = g["first"], g["verified"]
            return [
                CATEGORIES[key],
                per(first),
                per(updated),
                f"{first['correct']} → {updated['correct']} / {updated['n']}",
                f"{first['total']['mean'] / 1000:.3f} → {updated['total']['mean'] / 1000:.3f}",
            ]

        add(
            table(
                ["样本", "R3 首测命中", "R3 修正后命中", "含回退正确数", "平均秒数"],
                [
                    row(k)
                    for k in (
                        "previous",
                        "spoken",
                        "one_step",
                        "all_moves",
                        "contrast",
                        "continuation",
                    )
                ],
            )
        )
        m = recheck["stats"]
        add(
            f"复验使用新会话及请求 ID。前态逐字段相同的 {m['fast_repeats']} 个首测快路请求中，{m.get('fast_delta', 0)} 个存在原始记录差异。"
            f"空场景初始化会独立分配会话的 scene_id。保留所有物体编号和属性，只对齐空场景首次创建时生成的这个编号后，可比较 {m['paired_fast']} 轮。"
            f"其中 {m.get('different_allocation_only', 0)} 轮仅结果场景编号不同，{m.get('different_plan_or_effect', 0)} 轮存在路线、参数、实例或编辑效果差异。完整流程另行调用生成式模型，回复可能变化。"
        )
        add(notes_for("recheck"))
        traces = recheck.get("same_request_calls")
        if traces:
            add(
                table(
                    ["阶段", "可配对调用", "请求完全相同", "相同请求下输出有差异"],
                    [
                        [
                            title,
                            traces[name]["paired_traces"],
                            traces[name]["identical_payloads"],
                            traces[name].get("response_diff", 0),
                        ]
                        for name, title in (
                            ("context_decomposition", "C+D"),
                            ("task_understanding", "U"),
                        )
                    ],
                )
            )
            add(
                "同一轮内按阶段和调用顺序对应。只在请求体完全一致时比较响应内容，忽略 JSON 键顺序与空白。"
                "输出字段变化不一定改变执行结果。此项用于定位完整流程的波动，不能直接当作模型错误率。"
                "[原始调用索引与差异](round3/audit/paired-model-traces.json)"
            )
        fixed = A / "guard-comparison.json"
        if fixed.is_file():
            guard_data = read(fixed)
            assert (
                guard_data["first"] == recheck["parent"]
                and guard_data["lock"] == res["lock"]
            )
            same = [r for r in guard_data["rows"] if r.get("same_candidate")]
            released = [r["id"] for r in same if r["status"] == "allowed"]
            stayed = sum(r["status"] == "blocked" for r in same)
            res["fixed_model_audit"] = guard_data
            add(
                f"另固定首轮的模型输出、绑定和场景候选，单独重放被证据检查拦下的 {len(guard_data['rows'])} 条记录。"
                f"{len(same)} 条的待写场景与原记录完全相同，其中 {stayed} 条仍被保护，"
                f"{'、'.join(released) or '没有记录'} 通过。该核对不计入命中率。[逐条提交检查](round3/audit/guard-comparison.json)"
            )
        add(
            f"[首测数据](../{recheck['parent']}/round3/audit/draft-summary.json) · [逐项复测差异](round3/audit/recheck.json) · [颜色复验](../{recheck['parent']}/round3/audit/guard-replay.json) · [空容器条件复验](../{recheck['parent']}/round3/audit/predicate-replay.json)"
        )
    add("## 9. 证据与适用限制" if recheck else "## 8. 证据与适用限制")
    add(
        "代码和数据以 [冻结清单](round3/lock.json) 为准，分类器为 [编辑权重](round3/training/edit.npz)。本次工作目录的 Git 基线为 b3f3aa4，包含运行前已存在的未提交内容。未提交或推送，未更改正式服务，也未进行浏览器或机械臂运动回归。"
    )
    add(
        "· [逐轮 R2](round3/audit/events-old.json)　· [逐轮 R3](round3/audit/events-new.json)　· [移动回执](round3/audit/moved.json)　· [机器人核对](round3/audit/robot.json)　· [重复计时](round3/audit/repeat.json)　· [训练重合检查](round3/audit/disjointness.json)　· [运行环境](round3/environment.json)"
    )
    add(
        "目录沿用旧工具的数据布局，round2/old 为 R2，round2/new 为 R3。当前结果在顶层报告和 round3/audit 中。各组明细的 proof 路径指向本轮目录中的完整记录，包含原句、模型调用、场景及结果，便于复核。"
    )
    add(
        "120 条新增口语为手工标注的书面变体，96 条中文、24 条英文。与四套分类训练文本和已有测评原句做了规范化整句去重。语法、物名及场景仍可能相似，不能将本批指标当作未知用户总体成功率。历史回放用于回归，整个 354 轮里有 16 种表达与既有机器人分类训练文本重叠。原可比 95 条与 19 条移动均无此类重合。"
    )
    add("## 附录 · 未直接完成的编辑")
    add(
        incomplete(
            [
                (
                    (s, name),
                    [
                        r
                        for r in datasets[s]
                        if r["group"] not in ("guards", "move_robot")
                    ],
                )
                for s, name in [
                    ("edits", "原单步"),
                    ("supplement", "上轮口语"),
                    ("fresh", "上轮扩展"),
                    ("spoken", "新口语"),
                    ("contrast", "历史移动"),
                ]
                if s in datasets
            ]
        )
    )
    doc = "\n\n".join(s for s in out if s) + "\n"
    if final:
        res["review"] = notes
        res["recheck"] = recheck
        res["slices"] = finer
        res["paired_medians"] = medians
        res["workbook"] = str(BOOK)
        res["workbook_sha256"] = digest((ROOT / BOOK).read_bytes())
        res["invariance"] = {
            p.stem[9:]: read(p)["summary"] for p in sorted(A.glob("permuted-*.json"))
        }
        res["integrity"] = read(A / "disjointness.json")
        res["technical_attempts"] = [
            str(p.relative_to(ROOT))
            for p in sorted((R3 / "infra").glob("*.failed.json"))
        ]
        if recheck:
            original = ROOT.parent / recheck["parent"] / "round3" / "infra"
            res["technical_attempts"].extend(
                str(Path("..") / p.relative_to(ROOT.parent))
                for p in sorted(original.glob("*.failed.json"))
            )
        save(ROOT / "report.json", res)
    dest = ROOT / "report.md" if final else A / "draft-report.md"
    dest.write_text(doc)
    print(dest, len(doc))


if __name__ == "__main__":
    render("--draft" not in sys.argv)
