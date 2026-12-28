# V4.4 隔离实验

这个目录只在测试进程中构建候选规划器。Brain 正常入口不导入这里的模块。实验关闭控制执行，在视觉任务中仅生成预览。每个模型都使用相同版本的已有校验和编译逻辑。任务级命令不等于控制端已收到或已执行动作。

## 核对已有实验

在 robot_agent_brain 目录执行下面的命令。环境脚本默认选择本机本次实验目录。输入、输出和检查点都只在这个目录内查找。检查命令不需要下载权重或重放任务。部分汇总命令会在原位置重新生成同名统计文件。

```bash
export R="$PWD/var/fusion-v44/20261226-131101"
source scripts/fusion/v44/env.sh
python "$D/checks.py" CDEFGHI
python "$D/metrics44.py" CDEFGHI
python "$D/compare_full.py" ABCDEFGHI
python "$D/review.py" ABCDEFGHI
python "$D/paired44.py" full
python "$D/analysis44.py" full
python "$D/hardware44.py"
python "$D/validation44.py" "$(python "$D/promotion.py")"
python "$D/mode_review.py"
python "$D/evidence_audit.py"
python "$D/placement_review.py"
python "$D/support_audit.py"
```

如果只查看单条任务，可直接打开结果目录的 review.html，按链路、组号、失败类型筛选，或用以下命令查看保留的输入和裁决。

```bash
python - <<'PY'
from common import R,read
for label in "ABCDEFGHI":
    turns=read(R/f"full_scene/{label}/turns.json")
    for trial in turns:
        if trial["no"]==100 and trial["trial"]==1:
            print(label,trial["text"],trial["expected"],trial["actual"],trial["evidence"])
PY
```

## 样本和评分

- **固定输入**。inputs 下的 JSON 和清单锁定样本、顺序和 SHA-256。模块样本从 0 编号，完整场景从 1 编号。图片、历史数据库以及 Scene 保留原始路径引用。遇到哈希不符的历史输入应作为新的实验运行，不能接着旧结果覆盖。
- **初筛**。experiment.py 对每个模型和模板先取相同的 20 条。累计 6 条及以上错参、没有正确候选或至少 8 条协议错误的组合提前停止，P2、P6、P7 作为指定对照始终跑完。开发集选型优先看正确提议数减四倍错参，再看错参数、接分类器后的命中、延迟。选型分数只用于决定进入下一阶段的模板。
- **模块**。同一条语句与物体表给出一份原始输出。D、F、G、I 的正例先给正确的 Task。之后用真实分类器决定是否采用、是否要按另一个 Task 重新推理。分类器输出 standard 或记忆已阻断时，保留模块独立结果，系统侧视作未快速命中。直接规划的 C、E、H 没有指定 Task。对于本应回退的样本，任何受理都记为风险。动作授权另列，不用二次拒绝改写首次模型结果。
- **完整链路**。full.py 调用 AgentService，场景读写由存档 Scene 的测试适配器接收。缺少真实 RGB 时拒绝提供伪造画面。编译器检查对象、技能、参数、状态和依赖。full_grade.py 依据预先冻结的标签独立核对，支持明确标注的等价顺序。审阅查询答案使用 review.py，按问题编号和原始回复的摘要匹配，不按链路改分。paired44.py 按会话组配对首测，重复轮不计入分母。命令对照采用协议字段，未能证明底层轨迹、碰撞、物理容纳或运动成功。
- **视觉**。aligned.py 按三种观测来源核对同一语句。用图内局部编号和独立参照框核对被选实例，不跨图片沿用编号。points.py 单独固定已标注的目标，给出选点模型的上限诊断。独立目标区域不会出现在模型输入。协议有效与是否落入标注区域分开报告。
- **精简范围**。本轮按用户要求取消 120＋55 组浏览器回归，保留仅使用历史文本的网页表达盲测。三模式对照保留 V4.1 和一个对照方案，保留原始排名。B 与 C 两种视觉模式完全相同，因此选择不同视觉路径中顺位最高的 F。选择依据见 model_comparison/modes_selection.json。完整的原始排序及范围变化见 inputs/selection_policy.json 和 inputs/reduced_scope.json。
- **性能**。probe.py 是固定 P2 的协议吞吐。selected_speed.py 是已选模板的固定正例。matched_gpu.sh 是相同窗口、同输入、同服务参数下的独占与共驻对照。overhead.py 按请求内容逐字段匹配已归档的回答，仅用于拆分服务开销，不替代实时模型计时。
- **可信度**。所有错误均保留首次输出，因缺失历史持物快照而作废的试验单独存放。实验只对这些冻结样本及其路径配置负责。不同指令可能共享场景，重复测量不等于增加独立样本数。相同文本在不同物体编号或排序下会测到不同的绑定问题。

## 服务与恢复边界

| 脚本 | 作用 |
| --- | --- |
| storage.py | 读取本轮的 weights.json，按实际大小分配、恢复分块和校验。clean 仅接受本轮登记且没有被替换的文件 |
| serve.sh、queue.sh、stop.py | 隔离服务和健康检查。模型服务只监听回环地址，停止前检查进程归属 |
| common.py、experiment.py | 计算分类器与模块实验。已保存的编号与输入摘要相同时跳过已有结果 |
| integrate.sh | 分段执行 full、modes、vision 或 points。本轮不启动浏览器回归 |
| promotion.py | 在两类候选中沿用同一优先级，选一个用于三模式对照。不能改服务配置 |
| checks.py、validation44.py | 复核原始记录、单元测试差异、预览执行标记、图像摘要、会话总数和跨模式边界 |
| results.mjs、dashboard.py | 从现有证据生成对照工作簿和离线浏览页 |

实验使用 18100 的 CPU 向量服务、18127 的 27B 和 18112 的候选模型。测试 OLS 使用 18000。离线回放需要本次冻结的输入和对应 OLS 资产。

若有阶段中断，先看相应 logs、设备分配和磁盘剩余量。integrate.sh 仅在对应观测类型和并发设置一致时复用本轮的 27B。链路检查点记为独立的 JSON 或压缩 JSON，临时文件不作完成凭证。断点只复用同一实验中的已验证记录。跨模型、跨模板或改标后重跑应写入新的实验目录。

独立测试实验工具本身无需调用模型。为避免旧证据被覆盖，在独立测试目录写结果。

```bash
python -m pytest -q "$D/validation_tests.py" -o cache_dir="$R/runtime/tests/cache-local"
```

## 交付复核

交付清单包括报告、场景对照、选点图、工作簿与本次运行的实验脚本。在结果目录核验时，代码文件按相对路径读取，须保留原来的目录层级。

```bash
(cd "$R" && sha256sum --quiet --check checksums.sha256)
```

保留的 OLS 样本有两个来源。归档原表和修订样表分别覆盖 18 和 13 个场景，选项数相同，内容分布不同。不要把两份表的通过数直接相减当作版本收益。

三模式对照见结果目录下的 `regression/modes/review.md`。图片分支按原图哈希比对，同一原图可能有不同的对象表和编号。选点实验使用冻结的对象及支撑面，只评估点位与交接，不将选点结果作为视觉检测正确的证据。

