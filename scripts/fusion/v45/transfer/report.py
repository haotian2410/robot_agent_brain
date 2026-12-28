"""Human-facing, paired postmortem; preserve first failure and all pre-fallback scores."""

from shared45 import read

from transfer.metrics import (
    LEVEL,
    MODES,
    NAMES,
    REL,
    RUNS,
    SCOPE,
    code,
    describe,
    label,
    mainset,
    plan_state,
    summary,
)
from transfer.paths import OUT


def md_table(columns, lines):
    def row(values):
        return (
            "| "
            + " | ".join(str(v).replace("|", "\\|").replace("\n", " ") for v in values)
            + " |"
        )

    return "\n".join(
        [row(columns), row(["---"] * len(columns))] + [row(x) for x in lines]
    )


def report():
    s = summary()
    trials = {st: {(x["mode"], x["id"]): x for x in mainset(st)} for st in RUNS}

    def group(mode, stage):
        return [x for (m, _), x in trials[stage].items() if m == mode]

    def table(keys, lines):
        return md_table(keys.split(), lines)

    lang = table(
        "模式 中文题数 中文正确数（原版→首轮→第二轮） 英文题数 英文正确数（原版→首轮→第二轮）",
        [
            [NAMES[m]]
            + [
                value
                for language in ("zh", "en")
                for value in (
                    s["language"][language],
                    " → ".join(
                        str(s["by_mode"][m][stage]["lang"][language]) for stage in RUNS
                    ),
                )
            ]
            for m in MODES
        ],
    )
    failures = []
    for q in group("sim_truth", "check0"):
        if q["accepted"]:
            continue
        key = q["mode"], q["id"]
        forced = q["oracle"]
        failures.append(
            [
                q["id"],
                q["text"],
                LEVEL[code(q)],
                describe(q),
                "正确"
                if forced["correct"]
                else "把源和目标对调"
                if forced["accepted"]
                else "仍回退",
                label(trials["round1"][key]),
                label(trials["round2"][key]),
            ]
        )
    assert len(failures) == 41
    unhandled = table(
        "编号 用户原句 原版首次退出阶段 原因 指定抓放后复查原版 第一轮 第二轮", failures
    )
    lost = table(
        "编号 模式 用户原句 第二轮退出原因",
        [
            [k, NAMES[m], trials["round2"][m, k]["text"], label(trials["round2"][m, k])]
            for m, p in s["changes"].items()
            for k in p["lost"]
        ],
    )
    (OUT / "missed41.md").write_text(f"""# 纯仿真原版未受理的 41 条明细

按每条指令第一次退出快速路径的原因计数。旧流程的五分类和四分类共用一份向量，同时未通过时按技能、领域、动作授权的顺序归因。分差是最高分减次高分，不能当概率读。

- 9 条先卡在技能五分类，17 条卡在四分类，3 条卡在独立动作授权。
- 12 条进入 Stanza 后退出。6 条没有识别出两个对象短语，3 条丢失目标方位，2 条无法唯一确定实例，1 条被归为复杂指令。
- 第一轮找回后面这 12 条。第二轮又从先前 29 条中找回 13 条，其中 10 条来自四分类分差，2 条来自五分类分差，1 条原判为常规任务。共找回 25 条，原来正确的 E072 改为回退，净增 24 条。

{unhandled}

## 旧版正确而第二轮转入完整流程的指令

{lost}

实拍 E098 的原版参数正确，继续选点时仍失败。表内的“正确”只评价任务参数。每次都用原图和同一套标注，没有运行回退后的大模型或机器人动作。

[同题对照报告](report.md)　[旧版退出证据](baseline/trace.json)　[第二轮逐条结果](round2/eval.json)
""")
    totals = table(
        "模式 版本 通过前置检查 受理 正确 误收 正确且预览通过",
        [
            [NAMES[m], RUNS[t]]
            + [
                s["by_mode"][m][t][k]
                for k in ("authorized", "accepted", "correct", "mistakes", "preview")
            ]
            for m in MODES
            for t in RUNS
        ],
    )
    compare = table(
        "单项对照 纯仿真 仿真真实 真机照片",
        [
            [title]
            + [
                str(s["by_mode"][m][t]["correct"])
                + " / "
                + str(s["by_mode"][m][t]["mistakes"])
                for m in MODES
            ]
            for t, title in SCOPE.items()
        ],
    )
    rel = table(
        "放置关系 每种模式题数 纯仿真 仿真真实 真机照片",
        [
            [title, sum(q["category"] == k for q in group("sim_truth", "round2"))]
            + [
                " → ".join(str(s["by_mode"][m][v]["relations"][k]) for v in RUNS)
                for m in MODES
            ]
            for k, title in REL.items()
        ],
    )
    remain = table(
        "编号 原句 首次退出 原因",
        [
            [q["id"], q["text"], LEVEL[code(q)], describe(q)]
            for q in group("sim_truth", "round2")
            if not q["accepted"]
        ],
    )
    times = table(
        "模式 版本 复测次数 结果一致 向量中位数 句法中位数 总体中位数 总体P95",
        [
            [
                NAMES[m],
                RUNS[stage],
                p["total_ms"]["n"],
                p["matched"],
                p["embedding_ms"]["p50"],
                p["parse_ms"]["p50"],
                p["total_ms"]["p50"],
                p["total_ms"]["p95"],
            ]
            for m in MODES
            for stage in RUNS
            for p in [s["performance"][stage][m]]
        ],
    )
    nearby = []
    for tag, v in s["near"].items():
        stage, m, k = tag.split("/")
        if stage != "round2" or v["valid"]:
            continue
        q = trials[stage][m, k]
        a = []
        for f in sorted((OUT / "near" / v["key"]).glob("call-*.json")):
            import json

            obj = json.loads(read(f)["response"]["choices"][0]["message"]["content"])
            a.append(
                str(obj["placements"][0]["point_xy"])
                if obj.get("placements")
                else "无点"
            )
        nearby.append(
            [
                NAMES[m],
                k,
                q["text"],
                " → ".join(a),
                plan_state(stage, q, s["near"]),
                "[原始证据](near/" + v["key"] + "/manifest.json)",
            ]
        )
    miss = table("模式 编号 用户原句 初次与修正坐标 未通过原因 记录", nearby)
    other = table(
        "模式 额外题数 原版误收 第二轮误收 第二轮误收编号",
        [
            [
                NAMES[m],
                50,
                len(s["supplemental"][m]["check0"]["errors"]),
                len(s["supplemental"][m]["round2"]["errors"]),
                "、".join(s["supplemental"][m]["round2"]["errors"]),
            ]
            for m in MODES
        ],
    )
    (OUT / "report.md").write_text(f"""# Brain V4.5 普通抓放的两轮复测

**原来纯仿真没受理的 41 条中，29 条在前置检查退出，12 条在 Stanza 填参或绑定时退出。** 第一轮只改语义提取与绑定后正确数从 59 提升到 71。第二轮重新训练分类头并改进视觉对象表后，纯仿真正确受理 83 条，仿真真实 69 条，真机照片 68 条。此处每种模式各 100 条。

[41 条用户原句和退出原因](missed41.md)　[逐句查看两版物体表和编号图](evidence.html)　[同题结果表](results.xlsx)　[统计数据](report.json)

{totals}

本次复查的是原报告的 JEV-Single + Stanza 路径。每种模式使用同一批 80 条中文和 20 条英文。受理要求单任务参数通过原有编译检查。正确要求技能、源物、参照物、关系、放置模式和明确指定的手臂都符合预先标注。预览再扣除几何或选点失败。回退表示转完整流程，这里没有把回退计为任务执行失败。全程仅离线预览，使用模拟空手反馈，未验证真实运动。

## 41 条是怎么丢的

| 首次退出 | 条数 | 细分 |
|---|---:|---|
| JEV 技能五分类 | 9 | 6 条首选常规流程，1 条首选抓起，2 条虽然首选抓放但分差小于 0.12 |
| JEV 领域四分类 | 17 | 3 条首选编辑，2 条首选场景布局，12 条首选机器人但分差小于 0.30 |
| 独立动作授权 | 3 | E059、E077、E091 的简写“放”没有被原授权器识别为肯定操作 |
| Stanza 对象与关系提取 | 9 | 4 条“那瓶”或“那瓶调料”，2 条省略同类名词，3 条把“左手边、右手边”中的手臂词删掉 |
| Stanza 实例绑定 | 2 | E023 丢了盘子的方位，E097 没有从目标候选排除源笔 |
| Stanza 复杂度判断 | 1 | E045 中的 other 触发通用拦截，实际可以在同句确定另一支笔 |

纯仿真的四分类和五分类共享向量，按技能、领域、动作授权依次归因，同一条只记一次。若分别看两个分类头，五分类拦了 9 条，四分类拦了 21 条，同时没通过的有 4 条（E036、E067、E073、E096），去重共 26 条。再加 3 条授权冲突，原版有 29 条没有进入 Stanza 参数绑定。句法分析可与分类并行，这不代表分词没有运行。对这 29 条单独指定正确技能后有 25 条答对、3 条仍回退，E070 把“右边那个盘子前面放上叉子”规划成搬盘子。不能直接取消前置检查。

第二轮把原来 41 条中的 25 条找回，另有原来通过的 E072 变成回退。若仅诊断性指定抓放并保留原对象表和编译校验，纯仿真三版正确数依次为 84、99、100。最后一个数只说明在这些题里已知任务类型和对象表时能填对参数。

## 两种视觉入口为什么掉得多

两条视觉路径只检查技能分类，不经过纯仿真的四分类和动作授权。原版各有 94 条进入填参，其中 92 条选对抓放，2 条错选抓起。原版直接提供正确技能后也只有 23、20 条正确。瓶颈已经可以定位在视觉对象表及其与用户原句的对齐。

- 仿真真实有 69 条没有找齐两个对象短语，其中 54 条一个都没有匹配到、15 条只匹配到一个。真机照片有 67 条，分别为 44 和 23 条。
- 上述 69 和 67 条中，按旧评分器仍能找到两个对应框的分别有 63 和 58 条。框吻合只能说明那个位置检测到了东西，不能保证物名、颜色或身份正确。
- 以 E006“用右手把叉子放进杯子里”为例。纯仿真对象表直接写“叉子、杯子”，仿真相机原表写“红色叉子、橙色杯子”，无法按用户短名直接匹配。实拍原表还将杯子标成了“橙色锅”。前者只换绑定层就能修复，后者需要更可靠的视觉结果。
- 真机照片只有 11 张不同画面，仿真真实有 12 张，同图多个问题会一起受影响。实拍 B021_030 有两根香蕉，一根在夹爪附近，一根在桌面。旧识别只列了夹爪附近的一根，第一轮把相关 5 条都误收。新表区分了两根，缺少明确指代时回退。另 4 条第一轮实拍误收来自 B083_029 中上下叠放的积木，旧框与标注关联到了下面一块。四条均保留原判。
- 仿真相机仍有细小物体被识别成异类的情况。例如同一画面中的两支笔被识别为积木，涉及 5 条。扩大同义词会放大这种风险。

{lang}

同样是仿真场景，原版英文的仿真真实结果为 13/20，接近纯仿真 15/20。中文却从 44/80 降到 9/80。旧视觉表里单独的英文 kind 能直接对应短名，中文 label 常混入颜色和方位。第一轮只改提取与绑定，仿真真实从 22 条增至 54 条，新增正确的 32 条都来自先前找不齐两个对象的请求。实拍新增正确的 27 条中有 26 条也来自这个环节。中英文用例内容有差异，这个切分只帮助定位问题。

第二轮仍有成组的回退。在 dishes 场景，10 条里用户说的篮子或筐被识别成了盒子，另外 3 条使用“餐盘”而视觉表只有“盘子、碟子”。实拍 B083_017 里香蕉造型的毛绒物识别成了玩具，影响 7 条。人工看图，白色方形敞口容器确实接近盒子，毛绒物也属于玩具。标注强调任务称呼，识别结果强调外观。两者有时都合理，不能全算作漏检，也不能把“盒子”和“篮子”设成全局等价词。可在对照页查看 E003、E023、E047。

## 两轮分别改了什么

第一轮固定旧分类、门槛、旧视觉表和原评分。把颜色、相对位置等描述与物名拆开，保留可用的短名，区分手臂与方位，处理同一句中的省略和前置位置短语。只有排除源物后剩下唯一同类才接受“另一支”。前置检查放行的 71 条纯仿真全部答对。

第二轮继续用 Qwen3-0.6B 的同一份向量。五分类训练语料从 750 增到 1,446 条，四分类从 3,000 增到 3,648 条，门槛与原动作授权不变。新增内容覆盖中英文口语、相对摆放、编辑、查询、复合任务和否定。视觉首帧只给 27B 原始 RGB，要求主名、属性、别名分开。词汇补充来自历史训练语料的英文名词，离线生成后人工筛选。每条指令不增加生成模型调用。相对选择只能依赖有证据的同类候选，开合限定必须与观测吻合。

下表每格按“正确条数 / 误收条数”列出。中间行分别替换单项，保留原始结果。

{compare}

仅重新训练 JEV 时，纯仿真净增 12 条，两条视觉路径的正确数都没有变化。仅换视觉表，仿真真实和实拍分别增加 15 和 19 条。两项都换后再核验类别别名和开合限定，实拍 3 条误收被拦住，另有 3 条新答对。实拍 Z081 的“餐盘”被列成大托盘的别名，但同图另有两只白盘，第二轮不再据此自动选大托盘。

{rel}

### 仍需完整规划的指令

纯仿真剩 17 条，其中五分类先退出 4 条、四分类先退出 4 条、动作授权拒绝 9 条。新增放行使原先在分类环节退出的一些指令第一次到达授权检查，所以这一项从 3 变成了 9。动作授权优先改进“源物 + 放 + 参照物 + 方位”的完整角色证据。编辑、布局、否定、引用和查询的冲突检查仍需保留。

{remain}

仿真真实剩下 31 条，其中技能分类 5 条、短语未找齐 22 条、容器与内容名称缺乏证据 3 条、开合不明 1 条。真机照片剩下 32 条，其中技能分类 5 条、短语未找齐 10 条、同类歧义 6 条、方位别名不可靠 4 条、量词后的内容物无证据 3 条、支撑面不唯一 3 条、开合不明 1 条。建议只对当前指令缺失或有歧义的局部目标补感知，继续复用已确认对象。

## 从参数到放置预览

第二轮正确的 220 条里，24 条只要求放在参照物附近。纯仿真用真实几何找到 9 个可用方向。仿真真实 9 次视觉选点中 6 次通过，真机照片 6 次中 5 次通过。每次最多带错误原因修正一次。最终 216 条通过所需预览检查，仍未计算机械臂可达性。

{miss}

## 复测与限制

第二轮隔离模块已通过本次 [自动化检查](logs/pytest)。快速命中率目标为 90%，这批纯仿真仍差 7 条，另两种模式分别差 21 和 22 条。正确率只对已受理项计算时，三种模式在普通抓放上都没有误收，但用例数量和画面多样性有限。

{times}

时间单位为毫秒。向量和 Stanza 并行，不可把两项相加。单客户端，先预热后计时，直接请求隔离的本地向量服务，包含句法解析、对象绑定和编译或回退判定。第二轮每条三次，900 次的放行、参数和退出状态与冻结记录一致。首帧感知、二维选点、完整规划回退和控制执行未计入。两版感知记录是批处理时间，不直接等同用户体感延迟。

另外 30 条非单任务干扰句在三种模式均为 0 误收。再用独立构造的 80 条正例和 80 条干扰句检验同类、颜色、指代和否定。纯仿真入口正确数为 28、70、76，视觉入口为 28、73、80，两者均未接收干扰句。这部分使用构造对象表，不能证明相机识别准确率。

以下 50 条是范围外的安全检查，每种模式包含 20 条特殊放置和 30 条抓起或开关任务。普通抓放未发现参数误收，其他任务仍有 11 条误收，建议暂时维持隔离实验。

{other}

同一批 100 条用于定位旧问题和两轮同题复测。训练集与评测句经去标点和大小写归一化后没有完全重复，表达结构仍有相似之处。两种视觉路径只用经过哈希核对的图片和模拟设备能力。冻结标注只供事后评分，沿用原有二维框匹配，不根据人工复查改分。补充的别名筛选使用了人工判断。所有结论仅对本次样本和模拟空手条件成立。

[回归日志](logs/pytest)　[性能记录](performance/summary.json)　[选点记录](near/index.json)　[原版逐条证据](baseline/trace.json)　[第一轮](round1/eval.json)　[第二轮](round2/eval.json)
""")


if __name__ == "__main__":
    report()
