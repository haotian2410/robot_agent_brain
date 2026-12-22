# 统一上下文与语义拆分 V3

这是仿真 Brain 的可选服务模式。浏览器和 `batch --transport service` 共用 Web 入口。离线单次解析、资产点击、真机侧和控制端协议各自保留原入口。默认配置仍使用 [V2](fusion_v2.md)。

## 一轮请求的责任边界

| 阶段 | 负责的判断 | 读取的数据 |
| --- | --- | --- |
| C+D | 新任务、补充、修订、追加、跟进、取消、任务进度或澄清，输出有序子句 | 当前输入、最近五轮结构化摘要、独立保存的待办、条件、未决问题、可用引用和已确认持物语义 |
| JEV | 对需要新理解的子句一次批量分类 | 子句文本，四个路由为 `scene_edit`、`scene_layout`、`scene_query`、`robot_task` |
| 领域 U | 将各子句解析为本领域的结构化参数 | 补全后的单步指令和必要的引用角色。编辑、布局、查询分支各取所需真值。操作分支不接收 Scene、OLS、实际关节、图片、物体编号表和历史草稿 |
| 绑定与执行 | 核对集合、对象身份与权限，执行编辑、布局或查询，规划机器人技能 | 授权指针、当下 Scene、目录与实际装配和持物状态 |
| 确认 | 记录完整目标、未执行步骤、预测与已确认结果 | 场景提交回执、步骤台账和真实控制反馈 |

[协议](../src/robot_agent_brain/context_v3/contracts.py)和[动态 Schema](../src/robot_agent_brain/context_v3/schema.py)共同约束[提示词](../src/robot_agent_brain/models/prompt_templates/context_decomposition_v1.txt)。普通输入发起一次 C+D。输出截断时，先缩小单页，按同一快照从未覆盖的原文继续。结构或证据校验失败时有受限的纠正机会。分页和重试均计入实际调用。没有六步限制。所有页收齐且分类完成后才申请租约，核对会话、记忆与场景摘要，随后执行。

C+D 不接收原始对话日志、完整回复和场景转储，也不能指定执行路由或下发技能。`source_text` 保存原文，`instruction` 表示补全结果。原文区间、待办序号、角色授权和执行权限由 Brain 确认。对已解析任务的单字段修订可跳过 JEV 和 U。相邻机器人步骤跨页合并。场景编辑、布局、查询和确认会形成执行边界。中间失败后保留已提交的编辑，防止重放。

## 常见用法

- “新增两个苹果”再说“把它们改蓝”，第二步绑定已创建的对象组。上轮对象已删除时，使用旧引用会被拦截。
- “把苹果放入篮子”收到选哪一个的询问后说“左边那个”，复用原抓放的结构并重新绑定。继续说“换成托盘”只改目标。源对象已确认时保持原身份。
- “把香蕉放进去”已生成计划，再说“苹果也放进去”，未执行计划保留香蕉，已完成的抓放只追加苹果。`plan_ready` 不会产生已持物或已放置事实。
- “把它向右移动五厘米”已经提交，再说“改成十厘米”，需要区分此前累计目标和从当前位置再移动。不会自动撤销已确认的位移。
- “上次做完了吗”从已确认台账回答。“苹果现在在哪”读取当前现场。取消只清除待办。暂未支持同一会话在执行中插单。
- 引用授权区分源、目的地、被编辑对象、参照物、成员和排除集合。跨步 `step_1.result` 在本轮产生结果后解析。若前一段只有计划，不能据此把未发生的位移或持物当成事实。

## 本机隔离试用

先准备 [V2 的模型、OLS 和 WebEditor 环境](fusion_v2.md)。以下命令使用同一台机器上的 Qwen 主服务 8080、OLS 8000 和 0.6B 向量服务 8100。独立试用示例选用 8095 和 8504，运行前确认两端口空闲。测试期间不要复用在跑批测的浏览器页和数据库。

每个终端先执行相同设置。第一次启动前给 `FUSION_RUN` 选择空目录，重启测试使用相同值。

```bash
cd /home/cscvlab/lht/robot_agent_brain
conda activate robot_agent_integ
export PYTHONPATH="$PWD/src"
export FUSION_RUN="$PWD/var/fusion-v3/manual"
export FUSION_GATEWAY_PORT=8095 FUSION_BRAIN_PORT=8504
export FUSION_ROUTER=Qwen3-0.6B
export FUSION_ROUTER_WEIGHTS="$FUSION_RUN/router/fitted/06.npz"
export FUSION_EXECUTION_ENABLED=false
export ROBOT_BRAIN_CONTEXT_MODE=v3
export ROBOT_BRAIN_STRUCTURED_OUTPUT=true
export ROBOT_BRAIN_UNDERSTANDING_WIRE_FORMAT=compact_v1
```

1. 确认 `http://127.0.0.1:8100/v1/models` 已提供 0.6B 服务并且按 readout 模式启动。缺少时在单独终端运行 `bash scripts/fusion/start_router.sh 0.6 readout`。对话模式和向量模式不能占用同一端口。
2. 准备匹配 0.6B 模型的分类权重。可复用已核对的 `06.npz`，或用下面的命令生成。首次拟合需要 V2 文档列出的训练语料和 router 依赖。
3. 分别在两个终端运行 Gateway 和 Brain 命令。沿用本机 WebEditor 的认证配置。

```bash
mkdir -p "$(dirname "$FUSION_ROUTER_WEIGHTS")"
if [ ! -s "$FUSION_ROUTER_WEIGHTS" ]; then
    python scripts/fusion/fit_router.py 0.6 "$FUSION_ROUTER_WEIGHTS"
fi
```

```bash
python scripts/fusion/isolated_gateway.py \
  --web-root ../web-frontend-master --run "$FUSION_RUN/runtime"
```

```bash
bash scripts/fusion/start_brain.sh
```

打开 [独立测试页面](http://127.0.0.1:8095/)，登录并新建会话。检查 [服务健康](http://127.0.0.1:8504/health) 中浏览器绑定、OLS 一致性和分类器状态。未启用控制时，抓放的验收止于计划与 Commands。主动核对 `executed=false`。下列服务批测指令与网页共用同一条链路，输入路径换成自己的测试表。

```bash
python -m robot_agent_brain batch \
  --transport service --cases /absolute/path/to/matrix.xlsx \
  --agent-url "http://127.0.0.1:$FUSION_BRAIN_PORT" \
  --gateway-url "http://127.0.0.1:$FUSION_GATEWAY_PORT" \
  --output-dir "$FUSION_RUN/batch" --task-timeout 1200
```

## 诊断与回滚

- 查看 `metrics.context_decomposition`、步骤台账、原始模型调用与场景回执。分清“模型选择了哪个引用”“授权指针包含哪些实例”“场景实际提交了什么”。对照时保留首次结果、纠正次数、无效截图和被阻断步骤。
- [记忆投影](../src/robot_agent_brain/context_v3/projection.py)独立保存未完成目标，五轮之外仍可继续。重启后从本会话的持久化记录恢复。已提交场景与对话记录之间中断时，会话带有未完成写入标记。核实已同步的结果后需重新陈述剩余目标。执行或事务尚未确认时，先完成核验。
- 日志和快照包含用户原话与现场信息。私有保留 `$FUSION_RUN`，避免将其加入 Git。离线核验可运行 `python -m pytest brain_tests/test_context_v3*.py` 和 `python -m pytest brain_tests`。
- V3 要求结构化输出、Compact 和决策器地址，配置缺失会在启动阶段报错。推理失败不会静默改走旧协议。回滚时等待隔离任务完成，关闭此次启动的专用服务，回到原 V2 入口。若需另起 V2，使用另一个目录、V2 配置和 `ROBOT_BRAIN_CONTEXT_MODE=v2`，不要让两个进程共写任务库。保留 V3 目录供诊断，不覆盖旧会话。
