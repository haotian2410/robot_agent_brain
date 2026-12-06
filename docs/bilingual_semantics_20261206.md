# 中英文指令理解与规划验收记录

基线为 Brain `d6f129e`。本次交付覆盖 Brain、现有批测入口及两份可选的逐轮预期。真实模型探测仅调用任务理解，浏览器批测由使用方另行安排。控制端契约在本机只读核对。

## 已验证的行为

| 改动 | 判定依据 |
|---|---|
| 单臂目的地与回退 | 要求苹果入篮时，在苹果原处松爪的候选不能交付。只有验证后的候选才能生成 Commands。配方成功交付时来源记为 recipe，保留此前 Qwen 尝试和失败原因。 |
| 双语量值 | 原话中的长度、单位、所属操作和分句一同保留；Brain 计算米数。Full 与 Compact 的固定响应均覆盖左臂、左侧苹果和向右移动三种不同角色。真实 Qwen 的中英文对应句均给出左臂、leftmost、right 和 0.05 m。单臂 Atomic 2.0 仍按实际技能能力处理物体 MOVE。 |
| 对话焦点 | 最近的已确认对象及角色可供 D、U 和复合理解引用。发布引用受会话、场景版本及对象有效性约束。真实样例覆盖复数改色、单物抓取、参照物指代、另一只苹果和缺少先行项时澄清。 |
| 显式放置距离 | “放在 B 左侧 5 cm”采用从参照物外边界到候选区域中心的距离。编辑测试核对实际对象中心和越界拒绝；控制规划核对旋转基座的方向换算、可表达的基准和中转后的终端 put。运行时无法证明持物最终朝向时，机械臂路径会拒绝两物体外缘净距转换。 |
| 任务级回复语言 | 任务显式语言优先，其次沿用会话偏好，历史缺省为中文。排队、读取任务、命令行及服务结果保留有效语言。机器字段、对象 ID、任务计时继续用于判断实际状态。 |
| 批测断言 | 中文和英文原表各 41 个会话、74 轮。每种语言提供 14 条逐轮预期，覆盖第 21、24、26、30、31、32 行及其前置轮。按工作簿 SHA、会话、轮号和原句校验，按同义对独立判定两侧。调整过原表需同步更新对应预期文件。 |

## 真实 Qwen 探测与限制

实测服务为本机 llama.cpp，模型 ID 为 `/home/cscvlab/models/qwen3.8-27b/Qwen3.8-27B-UD-Q4_K_M.gguf`，温度 0，理解格式为 Compact v1。OLS 目录指纹为 `sha256:a98cb81659a9e70384815bf3e039b149fe48b725490f0bf1067f12f327e220b5`。每次请求的 Prompt/Schema 哈希、原始响应、token、延时和重试保存在本机 `var/semantics-20261206/`。

| 输入或观测 | 结果与证据文件 |
|---|---|
| 左侧苹果向右五厘米、抓起它、相对放置、数苹果 | 最初英文抓取漏目标、相对放置漏距离，保存在 `first-probe/`。调整请求约束后的五条响应保存在 `live-1.json` 至 `live-5.json`。 |
| 指定左臂、左侧苹果、向右 5 cm | `verified-A.json` 和 `verified-B.json` 均一次返回完整字段。 |
| 两只苹果改蓝、把苹果放在它旁边、没有有效焦点、另一只苹果移动 1 mm | `paired-C.json` 至 `paired-J.json`。成对检查候选集、目的地实例、澄清或排除依据。 |
| 苹果放到香蕉左侧 5 cm | 早期模型把方向词带入量值引文，协议校验拦截，保存在 `paired-K.json` 和 `paired-L.json`。收紧请求中可引用的长度短语后，两种语言各一次响应得到 0.05 m，见 `verified-K.json` 和 `verified-L.json`。 |
| 并发探测 | 并行提交约 2.9 万 token 的请求时曾遇到服务上下文不足。复验串行进行；成功样本不计入并发吞吐结论。 |

固定响应测试校验场景与命令，真实 U 探测校验模型响应。机械臂精度、仿真执行、完整浏览器过程和重复采样下的模型稳定率仍待单独测量。Control 的放置值指定候选区域中心，实际释放点与该中心的误差需要执行反馈才能检验。

## 自动回归

在 `robot_agent_integ` 环境运行附件中的三个定向 pytest 组，分别通过 97、214、64 项。四个配方离线回放通过，PickTransmit / PutTransmit / HoldTransmit / PourWater 依次为 11 / 11 / 6 / 16 条命令，状态均为 `plan_ready`、`executed=false`。

本次全量回归为 **2261 通过、2 失败、31 跳过**。同机未修改基线为 2230 通过、2 失败、31 跳过。失败用例名称相同。两项环境或 fixture 差异为当前 OLS 返回 11 个场景、测试断言仍为 7 个，以及 model:72 缺少关节清单。本机日志为 `before.log` 和 `final-acceptance.log`。

## 后续怎样用原表验收

先在独立实例上设置 **Brain 服务进程**的 `ROBOT_BRAIN_EXECUTION_ENABLED=false`，确认连接的是对应的 Agent、测试 Gateway 和浏览器。以下示例从仓库根目录运行；默认接口端口可按实际部署修改。原有命令可用于基线。

```bash
robot-brain batch --transport service --cases outputs/bilingual-operation-matrix/operation_matrix_zh.xlsx --agent-url http://127.0.0.1:8500 --gateway-url http://127.0.0.1:8099 --output-dir var/baseline-zh
robot-brain batch --transport service --cases outputs/bilingual-operation-matrix/operation_matrix_en.xlsx --agent-url http://127.0.0.1:8500 --gateway-url http://127.0.0.1:8099 --output-dir var/baseline-en
```

新版对同一对工作簿增加逐轮断言。两次运行应使用相同的模型、服务参数和初始场景。每个输出目录应专用于本次验收。

```bash
for lang in zh en; do
  case "$lang" in zh) locale=zh-CN ;; en) locale=en-US ;; esac
  robot-brain batch --transport service \
    --cases "outputs/bilingual-operation-matrix/operation_matrix_${lang}.xlsx" \
    --expectations "examples/bilingual_expectations/${lang}.json" \
    --response-language "$locale" \
    --agent-url http://127.0.0.1:8500 --gateway-url http://127.0.0.1:8099 \
    --output-dir "var/acceptance-20261206-${lang}"
done
python -m robot_agent_brain.batch_expectations \
  var/acceptance-20261206-zh/batch-*/summary.json \
  var/acceptance-20261206-en/batch-*/summary.json
```

每个语言目录只选同一轮运行的一个 summary.json。查看其中的 `semantic_statistics`、逐轮 `oracle.checks`、`oracle.errors` 和任务证据。对照输出中的 `both_correct / evaluated` 是两侧各自通过的比例；未取得必要证据的配对单列。计时分位数附样本数；没有采集的维度不能作为通过证据。查看语言时应同时核验回复正文与任务语言字段。计划验证还需检查 Commands 的对象、手臂、终点及跨臂依赖。

尚未运行用户保留的 120 条四大类矩阵、本轮完整双语浏览器批测及实体机器人执行。
