# Brain V4.12 ｜ 控制端共享状态图接口

**控制端收到一份 [轻量 Task](task_handoff_api.md) 后，按 `world_id` 和 `entity_id` 查现场，再以事件回写实际发生的变化。** 导航、定位、抓取、放置都可以在同一条 `PickAndPlace` 内完成。读图、收到任务、生成预览均不代表执行成功。

本版提供独立 Brain 实例和模拟联调。下文的 HTTP 地址只用于同机开发。随交付包提供 `world_graph.schema.json`（完整快照）与 `world_event.schema.json`（事件正文）。示例为协议说明，可运行的模拟流程见 [交接联测](task_handoff_api.md#联测)。

## 1. 访问与隔离

默认联调地址为 `http://127.0.0.1:18841`。控制端请求使用 `Authorization: Bearer <控制端图令牌>`。POST 统一使用 `Content-Type: application/json`。本地进程直接发送，不添加浏览器 Origin。图接口返回 JSON，成功状态码为 200。

| 配置或标识 | 含义与边界 |
|---|---|
| `world_config` | 指向私有配置文件。未配置时 R1 整合版仍可使用会话内图，不挂载本接口。 |
| `world_id` | 服务端分配的状态空间。真机工作区名称限 1～128 个 ASCII 字母、数字、下划线或连字符，保留前缀 `sim-`。一个实例配置一个真机工作区。 |
| `robot_id` | 控制端令牌绑定的机器人。单个工作区共享实体和历史，每台机器独立维护当前位置、视野和手部。读取时可见授权工作区内的其他机器人，写入时必须使用本机身份。 |
| `source` | 控制端写 `control`，Brain 写 `brain`。身份和令牌必须一致。 |
| `world_revision` | 整张图共享的递增版本，从 0 开始。每次成功写入新事件增加 1。预测、查询、选点和相同事件重试均不增加版本。 |
| `entity_id` | 工作区内的正整数稳定编号。删除后不复用。跨图即便数字相同也不能视为同一物体。 |
| `observation_id`、`local_id` | 分别标识观测和该观测内的物体编号。局部编号只在对应画面有效。 |
| `task_key`、`observation_revision` | 平台关联字段。与图的版本号、帧编号和双方的通知事件号各自独立。 |

真机控制端在私有配置的 `controllers` 内配置 `robot_id` 与 `token`。仿真真实控制端另配 `sim_session`，使用独立令牌，只能访问该场景会话当前绑定的图。真机图跨会话保存，取消任务和新建对话均不清空持物。仿真真实切换场景 ID、场景版本回退或显式变更 `scene_generation` 时生成新图。对于同场景同版本重置，调用方应主动改变 `scene_generation`。原图归档，旧请求不可写入新图。纯仿真继续使用 Scene。两种视觉模式均可在任务请求中显式传 `graph_only=true`。仿真真实仍需正常的 `scene` 和 `sceneDigest`，只跳过截图，且不可与 `quickCommandIds` 组合。

Brain 及各控制端令牌需互不相同，使用至少 24 个无空白 ASCII 字符。控制端只持有自己的图令牌。模拟接收端另有收任务的令牌。禁止共享私有配置文件或直接双写 SQLite。

## 2. 读取现场和历史

以下路径相对于 `/worlds/{world_id}`。

| 方法与后缀 | 返回值 |
|---|---|
| `GET` 根路径 | 完整快照，含 `world_id, mode, world_revision, retired, entities, robots, regions` |
| `GET /entities?entity_id=2,1` | 同一快照结构，按稳定 ID 筛选 `entities`。另支持 `kind` 和 `region_id` 精确匹配，多个条件取交集。空结果需重新定位。 |
| `GET /events?after=4&limit=100` | `{world_id, events}`，按版本升序返回严格大于 4 的事件。默认 100 条，每次可取 1～1000 条。用末条的 `world_revision` 续读。 |
| `POST /observations` | 写入当前机器人一份完整可见物体表，返回局部编号到稳定编号的映射。 |
| `POST /events` | 写入一次状态变化，返回版本与去重结果。 |
| `POST /placement` | V4.14 默认拒绝，返回 409 placement_request_disabled。仅旧模式支持。 |

**取物前至少核对以下事实。**

1. 图未归档，任务工作区与执行机器人一致。首次接收任务时核对规划版本。此后以每次写入回执的版本继续，若其他写入者改变了现场则重新读取。
2. 物体状态 `confirmed` 表示已有可信身份或状态记录。离开视野后该状态仍可能保留。`unverified` 需重新核验。`removed` 为删除记录，若有 `corrected_to` 可查询纠正后的候选并重新核对。
3. 只有当实例在 `robots[robot_id].visible_ids` 中、状态为 `confirmed`，且 `last_observation` 的机器人、非空观测号和相机均与当前视图一致时，才使用像素框或掩码。原图引用存在时一并核对。导航、抓放和视野失效后，旧框只供回查。
4. `robots[robot_id].hands` 中 `"arm1": 2` 表示持有物体 2，`"arm1": null` 表示已确认空手，缺少键表示未知。持物实体的 `location` 同时记录 `relation: "held_by"`、机器人、手臂和当前区域。
5. `location.target` 是承载物或参照物的稳定编号。`previous_location` 记录上次有明确参照物的位置关系。还原更早状态请查事件。每条事件包含原始变化、服务端时间 `at_ns` 和 `before/after` 差异，仅列出有变化的实体、机器人与区域。

## 3. 定位与观测

下面的协议示例假设工作区版本为 2，控制端已到桌面区域。编号由服务端分配，示例中的 `local_id=7` 不决定最终稳定 ID。

```json
{
  "event_id": "rgb-table-01",
  "event_type": "observation",
  "source": "control",
  "robot_id": "robot-01",
  "base_revision": 2,
  "changes": {
    "observation_id": "table-01",
    "camera_id": 1,
    "region_id": "desk",
    "image_size": [1280, 720],
    "objects": [
      {
        "local_id": 7,
        "kind": "drink",
        "label": "饮料",
        "color": "red",
        "bbox_2d": [150, 230, 220, 480],
        "location": {"relation": "on", "target_local_id": 3}
      },
      {
        "local_id": 3,
        "kind": "table",
        "label": "桌面",
        "support": "surface",
        "bbox_2d": [10, 180, 990, 990]
      }
    ]
  }
}
```

- `changes.objects` 是完整帧，最多 512 个实例。空数组表示当前未识别到实例，保留历史。必填 `local_id, kind, label, bbox_2d`。框按左上角为原点，向右为 X 正向，向下为 Y 正向，两轴分别归一化到 0～1000，顺序为左、上、右、下。四项为整数，宽高必须为正。
- 已核实同一实体时可指定已有 `entity_id`。未知时省略，由服务分配或保留候选。无可靠关联时检查响应中缺失的映射和 `robots[robot_id].pending`。先核验，再用新观测号提交明确关联。避免根据相同类名强行续接旧编号。
- `location` 可用 `target_local_id` 指同一照片中的对象，或用 `target` 指已有稳定实体。二者只选其一并配合 `relation`。可选关系为 `on, inside, left, right, front, behind, near`。
- 可选 `aliases`、`color`、`attributes`、`appearance`（三个 0～255 的 RGB 整数）、`open_state`（`open, closed, unknown`）和 `support`（`surface, multiple_surfaces, compartments, unknown`）。可用 `surfaces` 提供可见支撑区列表，每项包括 `bbox_2d` 与可选的正整数 `layer`。掩码用 `mask_ref` 传不透明引用。
- 需要 Brain 选点时，在请求**顶层**加 `image_base64`，内容为原始 RGB 图片文件的纯 Base64。服务计算 SHA-256 作为 `image_ref`，校验或补齐 `image_size`。图事件只保存引用。只给 `image_ref` 时，Brain 必须已有相同工作区内对应的图片。当前图接口没有下载原图或掩码的路由，控制端需从相机、平台或已有的引用存储取得原始数据。
- 本接口接收已定位的对象表。若仅有一张图片并需 Brain 自动盘点，走 [真机任务入口](task_handoff_api.md#真机任务入口)。`reuse` 留给已验证同一视角、对应关系及图像一致性的采集端，控制端新观测默认省略。

示例响应如下。JSON 映射的键为局部编号字符串，值为稳定编号整数。实际使用返回值。

```json
{
  "world_id": "workspace-01",
  "world_revision": 3,
  "event_id": "rgb-table-01",
  "bindings": {"7": 2, "3": 3},
  "duplicate": false
}
```

## 4. 写入控制回执

`POST /worlds/workspace-01/events` 每次提交一个已发生的变化。任务外的观测、导航也可更新状态。任务内的回执建议带上原始 `request_id`、`command_id` 及单调递增的 `sequence`，便于下一轮对话区分已完成和待执行步骤。

```json
{
  "event_id": "evt-grasp-01",
  "source": "control",
  "robot_id": "robot-01",
  "request_id": "req-001",
  "command_id": "1",
  "base_revision": 4,
  "sequence": 1,
  "event_type": "grasp_confirmed",
  "changes": {"entity_id": 2, "arm": "arm1", "holding": true}
}
```

| `event_type` | `changes` 示例 | 写入语义 |
|---|---|---|
| `hands_confirmed` | `{"hands":{"arm1":null,"arm2":2}}` | 手部完整快照。漏传一只手会使这只手变为未知。手间交接完成可用一次回执更新两只手。 |
| `grasp_confirmed` | `{"entity_id":2,"arm":"arm1","holding":true}` | 确认单臂持物。保留原位置，拒绝一物多持和占用手臂再抓取。 |
| `navigation_confirmed` | `{"region_id":"storage","nav_ref":"goal-02"}` | 更新本机区域及携带物位置，撤销旧视野。可附 `region_label`、`pose`。 |
| `placement_confirmed` | `{"entity_id":2,"arm":"arm1","target":1,"relation":"on"}` | 核对持物关系，写入目标并清空该手。可补充区域与位姿。 |
| `mechanism_confirmed` | `{"entity_id":5,"open_state":"open"}` | 只更新已核验的机构状态，使相关旧视野失效。 |
| `execution_failed` | `{"reason":"navigation_failed"}` | 只报原因时保留此前成功步骤。若手部或目标状态失去可信证据，再提供 `arm` 或 `entity_id`，使对应状态待核验。若实体仍明确由手臂持有，仅传 `entity_id` 不会取消持物，需解除手部证据时明确传 `arm`。 |
| `view_invalidated` | `{}` | 当前视角不再可用。保留持物与历史记录。 |
| `entity_corrected` | `{"entity_id":2,"label":"茶饮","reason":"checked"}` | 纠正名称、类别、属性、位置或开合状态。更正内容与理由保留在事件中。 |
| `entity_corrected` | `{"entity_id":8,"reassign_to":2,"reason":"duplicate_identity"}` | 已核实 8 号为 2 号的重复记录。8 号标记移除并指向 2 号。后续要重新核验关联。持物中不可直接合并。 |
| `entity_removed` | `{"entity_id":8}` | 确认移除并保留原记录。暂时遮挡或离开视野时不使用本事件。 |

三维位姿使用 `{"frame_id":"map","xyz_m":[1.2,0.4,0.0],"quaternion_xyzw":[0,0,0,1]}`，四元数可省略。机器人定位及坐标转换由控制端负责。

## 5. 到达目标后请求放置点

以下仅供显式 graph_first=false 的旧模式联调。V4.14 从用户请求一次性交接整批技能，控制端在执行期间自行确定落点，不回调此接口。

携带饮料到达货架后，先提交当前图像和已定位的货架。饮料可以被夹爪遮挡。支撑面与额外参照物必须在本机当前视野中。以下示例假设最新图版本为 7，当前观测号为 `shelf-02`。

```json
{
  "robot_id": "robot-01",
  "base_revision": 7,
  "observation_id": "shelf-02",
  "instruction": "把饮料放到货架第二层靠右的空位。",
  "members": [{"item_id": 2, "support_id": 1}]
}
```

向 `POST /worlds/workspace-01/placement` 提交上述请求。请求中的 `members` 支持 1～100 个成员，按稳定 ID 填写。可用 `reference_id` 区分参照物与真实支撑面。一次提交整组，保留原句中的层级、顺序和区域要求。

响应含 `placements`，每项提供 `item_id, support_id, point_xy, pixel_xy, observation_id, camera_id, image_size, image_sha256, coordinate_system`。`point_xy` 使用与框一致的千分坐标，像素值按 `round(x*(width-1)/1000)` 和 `round(y*(height-1)/1000)` 转换。空列表表示没有候选点，不可用默认坐标补齐。建议点仅供审核，控制端负责深度、碰撞、姿态和可达性验证。本接口不确认放置成功。

## 6. 重试、冲突和恢复

| 情况 | 处理 |
|---|---|
| 收到 200 且 `duplicate=false` | 保存返回版本。只有实体映射成功后才能使用对应稳定 ID。 |
| 请求超时或响应丢失 | 原样重发相同事件。服务按同一工作区的 `event_id` 去重。若返回 `duplicate=true`，回执是第一次提交时的版本，下一步先查最新图。禁止因此重复执行机械动作。 |
| 409 `event_conflict`、`observation_reused`、`stale_sequence` | 检查同号异内容、重复观测号或乱序。序号作用域为同一图中的来源、机器人与请求，不随命令号重置。查询历史核销，避免为旧回执换号重发。 |
| 409 `stale_world_revision` | 获取最新快照和增量事件。核对所涉实体、区域、手臂和已完成步骤。确认未入账且事实仍成立后才基于新版本提交。冲突未解时重新观测。 |
| 409 `stale_view`、`current_view_required` | 获取当前 RGB 并更新观测，再用新版本请求选点。旧点不可沿用。 |
| 409 `identity_conflict`、`holding_not_confirmed`、`gripper_occupied` | 暂停相关步骤，先补充定位或真实手部证据。 |
| 401 / 403 / 404 | 检查令牌、来源、机器人、工作区和仿真会话绑定。切换场景后重新获得本代任务。 |
| 422 / 413 | 检查请求结构、正整数 ID、坐标、图片内容和负载。去除图片后的单个图事件上限为 1 MiB。 |

预测结果单独保存。只生成 Task 不会修改物体关系。进程重启后从上次确认的版本续读。未确认的步骤先核对控制日志和状态图。即使已收到抓取确认，也不能推断导航或放置已经成功。
