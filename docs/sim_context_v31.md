# 仿真 Brain 的有序任务修订（V3.1，隔离试验）

目标是让用户能修改未完成任务的某一步，并能查明其余步骤为什么保留。版本按服务配置固定，默认值仍为 `v2`。本说明中的测试只生成仿真计划。任何 `plan_ready` 都没有证明实际执行。

## 运行

在独立的开发数据目录和 Gateway 上验证。原有 Qwen、OLS 和决策模型可只读复用。路径换为本机配置，路由模型必须配套对应的服务和权重，端口应避开正在运行的实例。

```bash
export FUSION_RUN="$PWD/var/fusion-v3-refactor/$(date +%Y%m%d-%H%M%S)-local"
export FUSION_BRAIN_PORT=8510
export FUSION_GATEWAY_PORT=8090
export FUSION_ROUTER=Qwen3-0.6B
export FUSION_EXECUTION_ENABLED=false
export ROBOT_BRAIN_CONTEXT_MODE=v3.1
export ROBOT_BRAIN_UNDERSTANDING_WIRE_FORMAT=compact_v1
export ROBOT_BRAIN_STRUCTURED_OUTPUT=true
bash scripts/fusion/start_brain.sh
```

需已有独立 Gateway 和浏览器连接。脚本只启动 Brain。约束输出、Compact 和路由器由配置校验，缺项会拒绝启动。`v31` 是 `v3.1` 的配置别名。注意本地 Qwen/OLS 及相邻项目目录沿用脚本约定。重现实验还应把 `FUSION_ROUTER_WEIGHTS` 设为同一份已经校验的本地分类器权重。有存档时，可把 `FUSION_VERSION_DIR` 指向含 `frozen/src` 和 `frozen/validation.txt` 的版本目录。脚本会核对存档。

## 一轮请求的处理

1. 从现有会话的事务状态、活动清单和能核验的历史结果创建一次性视图。最近五轮只提供必要摘要。历史候选集合没有执行权限，已删除对象的旧引用不可用。
2. C+D 只做一次上下文理解与拆分。`context_decomposition.v2` 是传输协议名称，和服务的 `context_mode` 分开版本控制。长请求的续页一直使用同一快照。收到完整清单前不能执行前半段。一次结构修复和分页分别记入诊断。
3. 按步骤身份和角色编译清单。已有步骤的顺序由数组决定。只把新增、需要分类的步骤交给 JEV，一次批量返回结果。修改参数只变更指明的字段。新动作需要单独的原文依据。对运动、删除、替换和原始场景保留独立授权检查，不能由模型自行授予权限。
4. 取得租约并核对快照、会话和版本后再激活。保留的步骤可复用已验证的领域结构。U 只解析本步，机器人 U 不接触完整现场、聊天历史、截图或实际持物状态。后续绑定、规划按需读取当前仿真真值。相邻机器人步骤合成一段，分页本身不分段。
5. 保存每步的来源、对象角色、操作、命令及回执。控制阶段沿用现行策略。已提交编辑在后续失败时保留，查询不提交，未执行提议可修改。未知和部分执行有独立的恢复限制。取消只处理未完成目标。

如果某一步还没有得到可用的领域结构，用户又明确给出了新的对象名，首次补做领域 U 时会收到 `role_names`。每个值只来自该角色有原文依据的名称，不能携带历史消息、实例编号或候选清单。此时还没有授权任何具体实例。随后仍要检查资产、当前场景和可选范围。已有可用结构的步骤直接按字段修订。某一步追问时，整段保留待办，不把尚未校验的草稿记作可复用计划。

## 三层身份

| 层次 | 标识 | 生命周期 |
|---|---|---|
| 模型视图 | `p1`、`n1`、`r1` | 当前快照的一项待办、一个新动作或一个批准的引用。下轮重新生成 |
| 语义步骤 | `goal_id`、`step_uid`、`step_revision` | 换序保留步骤身份，修改该步才增加步骤修订号。已确认或已撤回项不能再次恢复为待办 |
| 实现与下发 | `segment_id`、`operation_id`、`request_id`、`command_id` | 一段可以有多个语义步骤。先核对各操作的步骤归属，再按计划校验器的映射核对命令，禁止按列表下标跨层匹配 |

例如已有两项未执行的计划，本轮说“第二个放在右边，别的照旧”，以下表示只改第二步落点方向，仍引用同一目的物。

```json
{
  "intent": "update",
  "steps": [
    {"id":"p1"},
    {"id":"p2","edit":{"destination":{"relation":"right_of"}},"quote":"第二个放在右边，别的照旧"}
  ]
}
```

保留项只给 id。撤回项在 `removed` 单独列出 id 和原文，不能同时保留。新项用 n 开头，引用之前新建的一组物体可用 `refs.target = n1.created_set`。省略的旧项不会被自动丢弃。完整独立命令使用 `new_task`，借用既有实例做新动作使用 `follow_up`。状态查询、取消、歧义分别使用 `status`、`cancel`、`clarify`。

## 排查和回退

从任务的 `metrics.context_decomposition` 查看 decision、steps、revision、segments 和 records。先核对步骤原文和角色修订，再查命令、请求、事务回执及提交前后摘要。仅有模型候选、规划或轨迹文件不能更新已确认事实。首个错误和停止后的未执行步骤应分开看。故障调查可用同一请求的诊断文件，勿外发未脱敏的数据库、图片、路径或凭据。

同一个请求内禁止失败后改走其他版本。回退时等待本测试服务无活跃任务，停止该实例后，用原先的代码、启动参数、隔离目录与原版本数据库启动。分别设置 `ROBOT_BRAIN_CONTEXT_MODE=v3` 或 `v2`。开发版新写的数据不可直接覆盖旧数据库。V3.1 读取旧记录时只恢复能证实其身份和作用的步骤，无法拆分的聚合计划需要重新确认。

```bash
python -m pytest -q brain_tests/test_manifest_*.py brain_tests/test_context_v3*.py
python -m pytest -q brain_tests/test_dialogue_v31*.py
```

有序协议与快照生成见 `src/robot_agent_brain/context_v3/manifest/`。离线固定历史及连续回放使用 `scripts/fusion/dialogue_v31_fixed.py` 和 `scripts/fusion/dialogue_v31.py`。这两条路径保留无现场的旧对照条件，不能替代真实浏览器、对象绑定或回执验收。
