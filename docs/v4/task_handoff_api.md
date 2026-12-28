# Brain V4.12 ｜ 控制端轻量 Task 交接

**大脑显式传技能、参数、依赖和图版本。控制端按稳定 ID 查[共享状态图](world_graph_api.md)，完成定位、导航与技能内部规划后，分阶段回写实际变化。** 同一条跨区域抓放仍对应一条 `PickAndPlace`。图中没有等待领取的任务队列。

## 接入边界

| 方向 | 接口 | 本版行为 |
|---|---|---|
| Brain → 交接方 | 结果的 `handoff` 或 `GET /tasks/{taskID}/artifacts/handoff` | 提供 `task.handoff.json`。由联调脚本显式转交，Brain 不自动推送。 |
| 交接方 → 模拟控制端 | `POST http://127.0.0.1:18842/tasks` | 验收 `world_task/1`，回查状态图，幂等保存收据。 |
| 控制端 ↔ 状态服务 | `http://127.0.0.1:18841/worlds/{world_id}` 及子路径 | 读写实体、视野和执行回执。无需反传整图。 |
| 原有控制端 | `POST /brain` | 旧接口仍要求 `task_key, observation_revision, task, targets` 等旧版数据。保持原适配方式，不能直接接收新报文。 |

本版只做离线预览和模拟接收。启用共享图的仿真真实会话中，OLS 预设同样只生成预览。所有新 Task 必须同时满足 `dispatchable=false`、`executed=false`。`ready`、HTTP 202、已保存预测、已给二维点都不构成运动授权。纯仿真保持原有 Scene 路径。

## 最小交接

下例用于说明字段。假设第 4 版图中，饮料稳定编号为 2，货架编号为 1，货架在历史位置且当前不可见。传输时采用 `Content-Type: application/json` 和 `Authorization: Bearer <模拟接收令牌>`。交付包中的 `task_handoff.schema.json` 使用 JSON Schema Draft 2020-12。

```json
{
  "schema_version": "world_task/1",
  "request_id": "req-001",
  "world_id": "workspace-01",
  "world_revision": 4,
  "robot_id": "robot-01",
  "status": "review_required",
  "dispatchable": false,
  "executed": false,
  "commands": [
    {
      "command_id": "1",
      "skill_name": "PickAndPlace",
      "arm": "arm1",
      "depends_on": [],
      "parameters": {
        "PickUp": {
          "entity_id": 2,
          "target_semantics": {
            "name": "饮料",
            "selection": "specific",
            "constraint": "桌子上的饮料"
          }
        },
        "PlaceOn": {
          "entity_id": 1,
          "needs_localization": true,
          "placement_mode": "visual",
          "description": "货架上任意合适的空闲位置",
          "needs_placement": true
        }
      }
    }
  ]
}
```

| 标识 | 约定 |
|---|---|
| `request_id` | 该接收端范围内唯一。重试必须复用同一 ID 和原始内容。改计划应分配新 ID，并先核销已完成步骤。 |
| `world_id, world_revision, robot_id` | 标识本次规划用的工作区、图快照版本和机器人。首次接收需与授权现场一致。 |
| `task_key, observation_revision` | 对接平台时两项一起携带，保留平台标识和观测版本。与图版本、请求 ID、Brain 内部 `taskID` 分别使用。 |
| `status` | `ready` 表示交接结构就绪，`review_required` 表示仍有待确认项。控制端必须逐项检查角色、持物、视野与执行能力。 |
| `commands` | 按计划顺序排列，至少一条。每条 `command_id` 为唯一字符串，`depends_on` 仅引用前面已列出的命令号，不得重复。`arm` 取 `arm1` 或 `arm2`。 |

每个字段按 Schema 校验。另需逐条核验命令编号唯一性与依赖顺序。禁止从图中同名物体、照片局部编号、历史任务或其他机器人持物关系猜测该用户本轮指令。

### 技能参数

| `skill_name` | `parameters` |
|---|---|
| `PickUp` | 直接提供取物角色，例如 `{"entity_id":2}`。 |
| `PickAndPlace` | `PickUp` 为源角色，`PlaceOn` 为放置角色。两项是同一技能的参数。 |
| `PlaceOn` | 已持物时使用。放置角色字段直接置于 `parameters`，另加 `source` 指向已持有的角色，例如 `{"source":{"entity_id":2},"entity_id":3,"placement_mode":"relation","relation":"on"}`。 |
| `Open / Close` | 机构角色，可附正整数 `layer`。`distance_m` 和 `angle_deg` 至多提供一项。 |
| `Pour / PourWater / HandOver` | `source` 与 `target` 分别给出角色。双臂协作能力及实际持物手需另行核验。 |

**角色**必含 `entity_id`。已知实例用稳定正整数。用户明确指定的属性或位置条件应保留在 `target_semantics` 及对应任务参数中。`needs_localization=true` 表示仍需重新定位，即使已有 ID 也可能出现该字段。模型未指定有效 ID 时传以下完整角色，不用 `0` 代替未知。

```json
{
  "entity_id": null,
  "target_semantics": {"name": "货架", "selection": "any_matching"},
  "needs_localization": true,
  "placement_mode": "visual",
  "description": "放在货架上合适的空位",
  "needs_placement": true
}
```

`target_semantics` 必含 `name, selection`，可补充 `constraint, canonical_name, direction, color, layer, open_state, different_from`。`any_matching` 允许选择任一符合全部条件的对象。`unique` 需唯一匹配。`specific` 要求指定实例，指代不清时请求澄清。`held` 核对本机实际持物。`previous_location` 核对未被覆盖的历史关系与回执。控制端找到目标后先通过 `POST /observations` 创建或关联实例，使用返回的稳定 ID 记录后续状态。任务原文保持不变。

### 两种放置参数

- `placement_mode=relation` 必须带 `relation`，取 `inside, on, left, right, front, behind`，可带 `distance_m`。此形式不带 `description` 或二维点。
- `placement_mode=visual` 必须带 `description` 和布尔值 `needs_placement`。`entity_id` 是实际支撑物。需要时可用 `reference_id` 指另外的参照物、`group_id` 表示整体布局。用户对层级、区域、图案或顺序的要求应保留在描述中。
- `needs_placement=true` 时省略 `placement_2d`。V4.14 由控制端抵达后按整组描述自行确定位置，不回调 Brain。下文 V4.12 示例中的旧选点接口仅供 graph_first=false 兼容测试。
- `needs_placement=false` 时必须有 `placement_2d`，含 `item_id, support_id, observation_id, camera_id, image_sha256, image_size, coordinate_system, point_xy, pixel_xy`。采用 `image_normalized_1000`。核对支撑物、源物和当前相机图像后再审核点位。导航、视角变化或抓取后应重新检查。控制端自行处理三维恢复、可达性与碰撞。

## 接收与冲突恢复

模拟控制端接收后，按所有非空 `entity_id` 及 `reference_id` 查询授权图。新请求只在图版本一致、未归档、已指定实体仍为 `confirmed` 且随包点位与当前视图一致时接受。示例收据如下。

```json
{
  "request_id": "req-001",
  "world_id": "workspace-01",
  "world_revision": 4,
  "looked_up": [1, 2],
  "received": true,
  "duplicate": false,
  "dispatchable": false,
  "executed": false
}
```

| 结果 | 恢复动作 |
|---|---|
| 202 或超时 | 超时可原样重发。重复请求返回首份收据并置 `duplicate=true`，不会重新查图或推动执行。此时版本可能已经落后。 |
| 401 / 403 / 422 | 分别检查接收令牌、机器人或工作区格式、Schema 及命令依赖。 |
| 409 `request_conflict` | 同一请求 ID 对应了不同内容。查明是否已经受理旧请求。 |
| 409 `world_unavailable` | 检查图服务、工作区授权和会话代次。 |
| 409 `stale_world` 或 `binding_changed` | 重新读取快照与增量事件，核对已完成步骤和目标身份，再请求 Brain 重新规划。不要只替换旧报文中的版本号。 |
| 409 `stale_point` | 观测、相机、图像哈希或成员绑定已变。重新定位并获取当前有效放置点。 |

模拟接收只做契约和图引用核对，不验证物理可执行性。控制端开始后，后续事件使用各自最新 `base_revision`，同时保留原始 `request_id`、`command_id` 与递增 `sequence`。若抓取已成功但导航失败，先保留抓取回执，再报告 `execution_failed`，下次从真实持物继续。接收方重试、网络超时或进程恢复都不能触发重复抓取。

## 真机任务入口

只有受信任的 Brain 调用方使用 `private.json` 的 `brain_token`。模拟控制端只需 `controller.json` 中的接收令牌 `receiver_token` 和图访问令牌 `token`。三者用途独立。所有 HTTP 请求均使用对应的 Bearer 令牌。

1. `POST /sessions` 提交 `{"browserID":"lab","runtime_mode":"real"}`，保存 `sessionID`。仿真真实用 `sim_vision` 和原 Gateway 场景会话，按会话授权图访问。创建后不在同一会话切换模式。
2. `POST /startTask` 提交 `sessionID, browserID, clientRequestID, command, language, arms`。有照片时补充 `image_base64` 和 `camera_id`。真机只有共享图时显式传 `graph_only=true`，省略图片。平台关联时同时提供 `task_key`（如 `offline/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`）与正整数 `observation_revision`。
3. 仿真真实沿用原 `scene`、`sceneDigest`、会话字段和场景一致性校验。也支持显式 `graph_only=true`，仅跳过相机截图，不能省略场景和摘要，也不能与 `quickCommandIds` 组合。该模式使用共享图和操作记忆规划，不能以场景真值代替视觉识别。
4. 保存返回的 `taskID`。轮询 `GET /queryTaskResult?taskID={taskID}`。若系统请求澄清，在原会话用新的 `clientRequestID` 补充回答。只有实际生成 `handoff` 才转交。不要将问题、空结果、取消或失败转换为执行任务。
5. 交接方只转发 `handoff` 本身，不转发整个 Brain 结果、图快照、令牌、原图、历史或掩码。控制端通过[图接口](world_graph_api.md)查询位置、身份、当前视野和手部状态。

## 本次联调实录

以下为交付包 `control_examples/` 中的实测记录，编号与上方字段示例分开。两张照片模拟跨区域移动，货架由模拟控制端标注。大脑实际生成问题、任务和候选点。用户补充与物理动作回执均来自联调脚本。

| 顺序 | 结果 | 证据文件 |
|---|---|---|
| 1 | 用户说“把桌子上的饮料放到货架上”。Brain 反问“桌子上的饮料是指易拉罐吗？”。此时没有任务包。 | `turn1.result.json` |
| 2 | 脚本补充“对，就是桌上的易拉罐。”。图版本 6，生成一条 `PickAndPlace`，源物 4，货架 1，需要重新定位和选点。 | `turn1b.task.json` |
| 3 | 模拟接收端查到 1 和 4。重复提交同一请求收到去重收据。 | `turn1b.mock1.json`、`turn1b.mock2.json` |
| 4 | 模拟抓取、导航、重新观测。图版本 9，当前帧 `shelf-after`，模型给出千分坐标 `[340,540]`，对应 960 × 720 原图像素 `[326,388]`。 | `held.json`、`arrived.json`、`placement.result.json` |
| 5 | 模拟放置确认后，图版本 10，手为空。使用原版本再次请求选点收到 409 `stale_view`。 | `placed.json`、`stale.json` |
| 6 | 用户说“把刚才的饮料放回原来的地方”。本轮只有共享图。新抓放计划以 4 为源、5 为历史桌面，`selection=previous_location`。只生成返还计划，没有返还回执。 | `turn2.task.json`、`complete.json` |

## 联测

以下步骤供 Brain 仓库本机离线开发。使用独立目录、独立数据库与两个空闲回环端口。示例脚本依赖当前 R1 的配置、JEV、Qwen、OLS 与样例图片。保留原服务。本机 R1 模板默认访问 18667 的 Qwen 和 18660 的 JEV。若 18841 或 18842 已占用，请选择空闲环境，勿对其他实例运行该联测脚本。

在仓库根目录同一终端准备一次，脚本使用默认的 `workspace-01` 与 `robot-01`。运行完成后私有配置及数据库都留在本次 `.isolated` 目录，交付控制端时只提供脱敏证据、契约和文档。

```bash
conda activate robot_agent_integ
export R1="$PWD/var/integration-r1/20261228-0047"
export PYTHONPATH="$PWD/src:$R1/stack/stanza"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2
export RUN="$PWD/var/world-demo-$(date +%Y%m%d-%H%M%S)"
export LAB="$RUN/.isolated"
python scripts/fusion/v412/build_profile.py "$LAB" --template "$R1/live/preview.json"

python -m robot_agent_brain serve --config "$LAB/profile.json" \
  --host 127.0.0.1 --port 18841 --joint-inventory "$R1/live/catalog/joints.json" \
  --ols-url http://127.0.0.1:18650 --gateway-url http://127.0.0.1:18843 \
  >"$LAB/brain.log" 2>&1 &
brain_pid=$!
python scripts/fusion/v412/mock_controller.py "$LAB/controller.json" \
  --port 18842 --base http://127.0.0.1:18841 >"$LAB/mock.log" 2>&1 &
mock_pid=$!
```

确认两个进程均为刚启动的联调实例且就绪后，运行以下命令。脚本只向回环模拟接收端交接。测试中的桌面与货架为两张独立照片，货架身份及位置由模拟端提供，导航、手部状态与放置回执均为模拟。

```bash
curl -fsS http://127.0.0.1:18841/health
python scripts/fusion/v412/roundtrip.py "$RUN" \
  --table ../robot_agent_real/runs/decomposition_audit/20261216-174720/data/R000_036.jpg \
  --shelf ../robot_agent_brain/var/fusion-v411/20261227-233800/photos/shelves/4.jpg
```

运行后检查 `$RUN/control_examples/`。如服务询问是否为易拉罐，脚本会用模拟用户回复确认。确认后应只产生一条跨区抓放。模拟端重复接收返回去重收据。依次检查 `held.json` 的持物、`arrived.json` 的新视野、`placement.result.json` 的候选点、`placed.json` 的实际模拟位置、`history.json` 的历史及 `turn2.task.json` 的返还目标。`complete.json` 中 `returned_to` 应等于 `origin`，`executed` 保持 `false`。返还仅生成新任务，图中不应凭预测把饮料移回桌面。

清理时只停止当前终端刚启动且仍属于本次联测的两个进程。保留证据目录。重新跑完整演示时使用新目录，从空图开始。
