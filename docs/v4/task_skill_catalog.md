# 任务技能目录 task-skills.v4.1

由 Brain 内的 TaskSkillCatalog 生成。item、target 指向对应观测内的物体。任务层维护顺序和依赖。控制端负责技能内部的运动。表中映射仅表示协议形态，不能替代设备和会话能力检查。

| 技能 | 角色 | 语义 | 单臂仿真映射 | 双臂原生映射 |
|---|---|---|---|---|
| PickUp | item | 空手拿起后继续持有 | PickUp | PickUp |
| PlaceOn | item、target | 将当前持有物放到目标并松开 | PlaceOn | PlaceOn |
| PickAndPlace | item、target | 空手完整搬运，放入封闭机构先打开 | PickAndPlace | PickAndPlace |
| Open | item | 空手打开机构，已开时复用 | Open | — |
| Close | item | 空手关上机构，仅在要求时调用 | Close | — |
| Pour | item、target | 单臂从源向静置容器倾倒，倒完持源 | — | — |
| PourWater | item、target | 双臂协作，分别持源和接收容器再倾倒 | — | Pour |
| HandOver | item、target | 交出臂已持物，接收臂空闲，目标是交接点 | — | — |

## 使用约定

- 视觉任务的 step 从 1 开始，保留同一子句的多个目标。参与放置的对象逐个编号，relation 可为 inside、on、left、right、front、behind 或 visual_placement。
- 纯仿真使用角色协议。PickAndPlace 使用 sr、ds、pt。PlaceOn 的 t 是已持有实例，ds 是目的地。Open、Close 的 t 是机构，layer 为自上而下从 1 起算的层号。无法唯一绑定时停止。
- 单臂 Pour 仅预览。双臂 PourWater 按当前夹持状态补齐必要抓取，调用协作 Pour。HandOver 沿用老协议衔接，未接入原生双臂执行。
- 原有特殊运动和 4.1 方案保留独立兼容路径。两种视觉模式均不开放执行。物体角色齐全、姿态提议有效也不等于控制端执行成功。
