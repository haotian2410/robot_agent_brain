# 双臂技能与 Commands 4.1 对接说明

这份文档用于 Brain 与 Control 接口评审。技能名称、参数、动作效果以控制端发布的技能契约为准。本文标记为待确认的协作能力，需双方对齐后才能进入执行联调。

Brain 的四项组合任务、版本化任务图、请求级可达性证据及可重放的 4.1/失败反馈样例见[双臂任务接口样例](../examples/dual_task_recipes/README.md)。样例中的协作能力由测试契约声明。

## 1. 双臂命令

Brain 将自然语言解析为操作，绑定场景实例 ID，确定左臂或右臂，并生成一份 Commands 4.1。控制端负责按依赖执行，决定实际调度、感知、IK、碰撞和轨迹。夹持状态及场景最终结果以控制端反馈为准。

| 字段 | 含义 |
| --- | --- |
| `schema_version` | 固定为 `"4.1"` |
| `request_id` | 本次控制请求编号 |
| `scene_id`、`scene_version`、`scene_digest` | 本次规划使用的场景身份，摘要为 64 位小写十六进制 |
| `robot_setup_revision` | 当前机器人装配修订 |
| `skill_contract_revision` | 规划所用的控制技能契约修订 |
| `commands[]` | 命令列表，以 `arm` 区分左右臂 |
| `command_id` | 请求内唯一命令编号，用于依赖与反馈。Brain 在请求内另存它与子任务的对应关系。 |
| `skill_name` / `parameters` | 已注册技能 / 该技能的 JSON 参数对象 |
| `depends_on` | 必须先成功的跨臂命令 ID 列表 |

同臂命令按数组中的出现顺序逐条执行，前一条成功才能开始下一条，跨臂只表达用户任务明确需要的先后关系。单个语义操作的命令归同一只手。同一任务可以只有一只手有命令，仍使用 4.1。依赖图必须无环，前置命令失败后，依赖它的命令标为未执行。两条异臂命令之间没有直接或间接依赖时，计划未规定它们的先后，能否同时执行由 Control 根据能力与现场决定。4.1 命令外层没有资源组、同步组或持续持物约束。

下面是协议形状示例。版本、场景摘要和 `home` 均需换成联调场景实际值。示例假设控制契约已注册 `move_to` 并配置了两臂各自的 `home`。

```json
{
  "schema_version": "4.1",
  "request_id": "dual-review-001",
  "scene_id": 12,
  "scene_version": 3,
  "scene_digest": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "robot_setup_revision": 1,
  "skill_contract_revision": "example-only",
  "commands": [
    {"command_id":"L1","arm":"left","skill_name":"move_to","parameters":{"target":"home","planning_method":"joint"},"depends_on":[]},
    {"command_id":"R1","arm":"right","skill_name":"move_to","parameters":{"target":"home","planning_method":"joint"},"depends_on":["L1"]}
  ]
}
```

## 2. 技能注册与任务装配

请 Control 提供机器可读的技能契约和一份与之对应的技能说明。现有 Brain 契约包含 `revision`、`supported_protocols`、`expansion_level`、`skills`、`operation_semantics`。每个技能注册参数 JSON Schema 和对象参数角色，角色对应源对象、目的地或参照物。持物效果可声明保持、抓取或释放。已有普通操作仍支持旧接口的 operation_semantics 校验。表格中的组合任务图由 Brain 独立版本化，控制端的技能清单只描述叶子能力。技能及参数未注册时，Brain 不根据技能名称猜测。

| 任务 | 人工检查顺序 | 接口状态 |
| --- | --- | --- |
| 双臂分别放置 | 核对每个物体归属、抓取与释放对象。每臂内部沿用已注册的抓放链。只有任务明确要求“左臂完成后右臂开始”时才添加相应跨臂依赖。 | 第一组联调首选，须先确认双臂设备配置和技能注册。 |
| 双臂交接 | 交出侧先到交接位。接收侧成功握持后交出侧才能松手，接收侧随后移走。握持失败时须知道哪只手仍持物。 | 待确认协作技能、接收确认、失败后的持物状态与命令模型。普通 `pick` 和 `put` 的先后不足以表达交接约束。 |
| 双臂倒水 | 接收容器先到位并在倾倒期间保持。倒水侧随后倾倒、回正、撤离。最后由 Control 报告实际完成状态。 | 待确认协作技能、倾倒参数、持续保持和成功判据。现有 4.1 依赖只表达先后。 |

交接和倒水由 Brain 按自身维护的版本化任务图展开，一个父任务对应多个逐臂子操作。4.1 的每条命令和每个子操作仍只指定一只手。接收臂抓牢确认、倾倒期间持杯稳定由 Control 保证，联调前需用成功和失败反馈验证这些保证。

## 3. 执行反馈与验收

反馈字段属于待对齐的输入输出协议。建议先由 Control 给一份真实成功样例及一份部分失败样例，包括请求 ID、逐命令 ID 和状态、首个错误码、哪些后续命令未运行、每臂最终关节与持物状态、最终场景和轨迹的关联。若有命令并行，请额外提供实际开始和结束顺序。桥接层据此适配，不把产物存在当作执行成功。

第一轮先在已注册的双臂场景测试两个独立放置动作，再测试明确跨臂先后，以及前置失败时从属动作停止。人工核对左右臂、场景对象 ID、依赖、抓持与释放时机。当前 Brain 可以进行 4.1 计划与协议检查，Web 实时下发仍需 Control 和桥接共同接通。

Brain 实现参考 [Commands 4.1 Schema](../schemas/commands_sequence_v41.schema.json)、[命令模型](../src/robot_agent_brain/contracts/commands_sequence_v41.py) 和 [技能契约](../src/robot_agent_brain/contracts/control_skill_contract.py)。

## 本地执行接口核对（Control 2f22112）

Brain 维护表格中的父任务、子任务、角色和依赖顺序，当前图版本为 `brain.dual_task_graphs.v2`。控制端只需说明支持的原子技能、参数及执行反馈。控制端可以在叶子技能内部安排接近、倾斜和复位等动作。

当前运行器在 `execution/resources/resolver.py` 的 `SceneResourceCoordinator.resolve` 校验版本 2.0。`demo/run_demo.py` 使用一组 backend 和运动学对象串行执行列表。`atomic_skill/pour.py` 实现持瓶臂的无液体模拟倾倒。现有接口按场景对象名读取 pour 的 source/target，其他抓放指令通过场景对象 ID 寻址。

已生成的 4.1 计划可以形成交付包。包中保存原始 Commands、场景、左右臂绑定、初始持物状态、场景摘要以及 ID 到控制传输名称的映射。包含双臂子操作的计划只按 4.1 导出。控制实际执行前需要双臂装配与执行入口、跨臂依赖与失败停止、双臂末态及相关轨迹；持杯稳定或接手抓牢由执行方反馈。现场没有有效技能契约时，Brain 可报告未绑定的任务图草案。
