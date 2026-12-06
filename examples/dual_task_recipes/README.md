# 双臂任务配方与 Commands 4.1

这个目录用于 Brain 与 Control 核对规划接口。四个案例共用一个双臂测试场景和一份控制技能契约。每个案例给出自然语言指令、U 的预期语义、逐臂初态、Control 提供的规划事实、完整 Commands 4.1、父子操作路径及预期持物状态。交接和倒水还各有一份逐命令失败反馈。所有设备、位置与能力声明均为测试数据。

| 文件 | 任务结束时的预期状态 | 要检查的依赖 |
| --- | --- | --- |
| [PickTransmit.json](PickTransmit.json) | 左臂持瓶，右臂空闲 | 右臂经公共托盘放瓶并回 home 后，左臂才抓起同一物体 |
| [PutTransmit.json](PutTransmit.json) | 瓶在终点托盘，两臂空闲 | 左臂从持瓶状态开始，右臂等左臂撤回后再抓瓶 |
| [HoldTransmit.json](HoldTransmit.json) | 右臂接到左臂原持的瓶 | 收手的 pick 必须确认抓牢，才能放行交手的 release |
| [PourWater.json](PourWater.json) | 瓶与杯各回自己的落点，两臂归位 | 持杯臂到位后倾倒臂才执行 pour。杯子失稳时，后续放回和归位命令均停止 |

## 重放

在仓库根目录使用 Brain 的 Python 3.11 或 3.12 环境运行。默认从样例读取任务理解结果，再通过正常会话入口重新绑定对象、递归展开、逐字段比对命令。附带的英文场景名称和中文别名用于隔离重放。

```bash
PYTHONPATH=src python examples/dual_task_recipes/check_plans.py
```

如需测试真实模型，在命令后添加 `--base-url` 和 `--model`，可用 `--case HoldTransmit` 选择单项。这条路径调用 D、U 和双臂配方选择，仍只做规划。使用该目录的场景、[profile](profile.json) 与[技能契约](control_contract.json)，不连接机械臂。

## 任务图和控制接口的来源

单臂和双臂共享本次评审的技能接口。Brain 默认加载随包发布的 `skill_planning_atomic_v1.txt`；部署可以通过 `control_skill_prompt` 指定外部新版文件。文档第 4 节是任务图示例。规划使用 Brain 的 `dual_task_graphs.json` 展开任务，执行器接收 `approach`、`pick`、`pull`、`pour` 等子任务技能。技能内部的感知、轨迹和夹爪控制由 Control 实现。

1. **技能契约**。通过 `control_skill_contract_path` 发布版本化 JSON。Brain 单独在 [dual_task_graphs.json](../../src/robot_agent_brain/planning/dual_task_graphs.json) 维护任务图、角色与调用顺序。每个节点引用已注册的配方或叶子技能，`$object` 等参数取自当前节点输入。单臂配方继承当前臂，双臂配方用 `primary` 和 `other` 指定角色。Brain 修改任务图时更新图版本，控制端修改叶子技能时更新技能契约版本。Brain 在选用图时检查子图引用、循环和缺失参数，并在导出时用叶子参数的 JSON Schema 复核。本示例在单臂 PickAndPlace 的两段之间选择撤退，open/close 的推拉叶子保持夹持，随后显式 release。Brain 维护者按实际叶子技能的释放语义选择节点。
2. **本次规划事实**。通过 `cooperation_facts_path` 读取案例中的 `control_facts` 对象，可配置为文件或目录。目录模式按 `SHA256(request_id 的 UTF-8 字节).json` 读取，每个请求使用独立文件。Control 应在完整写入后原子替换文件。Brain 核对请求 ID、场景摘要、profile、装配修订和技能契约修订。中转点、交接点、倾倒点和各自的放回点使用当前场景对象 ID。用户明确指定的交接或中转点必须与 Control 的已注册位置一致。每臂 home 和持续持杯、确认接收抓牢等保证由 Control 明确声明。

自动中转还要按操作、动作、请求臂、物体、目标和公共区匹配 `transfers`。只有请求臂直接不可达、协助臂能完成该动作且双方可达公共区时才选用中转。直接可达或缺少有效证据时保留普通规划。如 Control 已确认不可达且协助条件也不成立，则返回不可规划原因。

## 分解与执行边界

D 将协作视为一个机器人目标。U 绑定语义角色，其中 `arm` 对中转指请求臂、对交接指交出臂、对倒水指倾倒臂。有注册配方时，Qwen 的 `dual_operation_planning` 阶段只选择满足该目标的配方。Brain 负责展开固定图，为逐臂子操作生成独立的 `operation_id` 并写入显式依赖。父任务的前驱连到第一个子操作，后继等最后一个子操作完成。Brain 在规划记录的 `command_operation_map` 中保存命令到子操作的映射，结合 `skill_plan_validation.recipe_paths` 可以查回父任务。同臂按数组顺序执行，`depends_on` 只引用跨臂前驱的 `command_id`。一条命令失败时，其同臂后继和等待它的另一臂命令均不能继续。

用户省略左右臂时，在线规划先用同一场景的相机画面、实例框和机械臂标签分配角色。倒水时需同时看见两臂、倾倒容器和接收容器。模型选择倾倒臂，另一臂按配方持杯。视觉证据不足时请求澄清。上述四个重放样例显式指定主臂，因此可以离线验证命令展开。

单臂会话继续走 Atomic 2.0，识别到需要双臂的任务后在技能规划前返回模式错误。双臂会话中只动一臂的普通操作仍走 4.1。样例中的持物状态是规划预期，持稳与接收确认依赖 Control 实现。4.1 仍返回 `plan_ready / executed=false`，真实执行和反馈传输由后续联调交付。
