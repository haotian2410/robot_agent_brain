# Brain V4 三种运行模式对接说明

适用对象为 WebEditor 与 Gateway 开发。基于 2026-12-23 本地 V4 分支，协议为 `brain-web/2`。

**在新建会话的 `POST /sessions` 请求体中传 `runtime_mode`。** Brain 创建会话时保存模式，后续按 `sessionID` 读取。切换模式要新建会话。任务请求可以再带同值做校验。模式不写入 Scene、用户指令或控制命令。

## 1. 三种模式

| 前端显示 | runtime_mode | 任务输入 | Brain 使用的信息 | 当前可用能力 |
|---|---|---|---|---|
| 纯仿真 | `sim_truth` | 指令 + 同一帧的 Scene 与版本摘要 | 仿真真值，机器人特殊布局另取相机画面 | 编辑、布局、查询、机器人规划。执行由服务配置和具体技能决定 |
| 仿真真实 | `sim_vision` | 指令 + 与纯仿真相同的 Scene 信封 | Brain 通过 Gateway 取仿真相机 RGB，模型只读视觉证据、操作记忆与设备能力 | 仅机器人规划与预览 |
| 真机 | `real` | 指令 + 本次 RGB 图片、相机编号、臂数 | 本次真实照片、操作记忆与设备能力 | 仅机器人规划与预览，不驱动真机 |

新建会话省略模式时默认 `sim_truth`。恢复已有会话省略时沿用已保存值。两种视觉模式关闭编辑、场景布局、场景问答和 JEV，排列按机器人操作处理。纯仿真普通排列走场景布局，明确指定机器人排列时走机器人布局。带二维放置点的任务在三种模式下均只提供预览。

## 2. 谁调哪个接口

浏览器继续通过已鉴权的 Gateway 访问 Brain。Brain 只接受本机 Host 并检查请求来源。下表中标为“待接”的部分需要前端项目修改，不能直接在旧 Gateway 上测试。

| 节点 | 浏览器 → Gateway | Gateway → Brain | 对接状态 |
|---|---|---|---|
| 查看服务支持的模式 | 建议新增 `GET /api/agent/capabilities` | `GET /brainCapabilities` | Gateway 待接。现有 Gateway 同名 `/brainCapabilities` 返回的是 Gateway 自身能力，保留它 |
| 新建或恢复会话 | `POST /sessions` | `POST /sessions` | 两端已有，Gateway 需透传模式 |
| 刷新、恢复当前页面 | `GET /api/sessionState?browser_id=…` | `GET /sessionState?browser_id=…` 或按会话查能力 | Gateway 需回传模式与能力 |
| 查指定会话能力 | 建议新增 `GET /api/agent/capabilities?sessionID=…` | `GET /brainCapabilities?sessionID=…` | Gateway 待接，需检查会话归属 |
| 提交指令 | `POST /api/agent/jobs` | `POST /startTask` | 仿真沿用现有路径。真机照片分支待接 |
| 进度、结果 | 沿用现有 jobs 查询与事件推送 | `GET /queryTaskState?taskID=…`、`GET /queryTaskResult?taskID=…` | Gateway 需保留预览字段 |
| 查看产物 | `GET /tasks/{taskID}/artifacts/{name}` | 同路径 | Gateway 需扩展文件白名单 |

所有 POST 使用 `Content-Type: application/json`。新建前可查 `runtime_modes` 决定按钮可用性。指定会话必须带 `sessionID` 查能力，不带时返回纯仿真的默认能力。旧服务若没有 `runtime_modes`，仅开放原有纯仿真入口。

## 3. 新建、恢复和切换

前端模式选择器绑定到**新会话**。显式新建、首条消息自动建会话、加载预设场景自动建会话等入口都要传选择值。以下为拟对齐的浏览器请求，也是 Brain 已接受的最小建会话请求。三种模式任选其一。

```json
{"browserID":"browser-01","runtime_mode":"sim_truth"}
```

```json
{"browserID":"browser-01","runtime_mode":"sim_vision"}
```

```json
{"browserID":"browser-01","runtime_mode":"real"}
```

仿真端原有的 `expectedScene` 只发给 Gateway，Gateway 按原逻辑转换为 Brain 的 `scene`。可在仿真会话创建时指定 `camera_id`，省略时由 Brain 自动选相机。真机会话建议不带仿真 Scene 与相机，拍照来源用每条任务的 `camera_id` 表示。

Brain 建会话成功响应节选如下。示例 ID 需替换为实际返回值。

```json
{
  "sessionID": "session-01",
  "browserID": "browser-01",
  "runtime_mode": "sim_vision",
  "execution_enabled": false,
  "operation_only": true,
  "active": true
}
```

- 保存返回的 `sessionID` 和 `runtime_mode`。若请求的是视觉模式而返回字段缺失或不一致，停止发送任务并提示接口未对齐，禁止静默降级。
- 恢复时调用同一个接口并带原 `sessionID`。可省略模式或传原值，不能用另一种模式覆盖。切换模式时不带旧 `sessionID` 创建，等成功后再切换 UI。切换失败保留原会话。
- 刷新、从历史恢复、切换标签页后，以服务端当前绑定为准。Gateway 需要在会话、会话关联的会话历史和状态响应中保留模式。Brain 的 `GET /sessions?browser_id=…` 返回 `sessions[]`，列表项用 `id` 和 `runtime_mode`，执行能力另查。Gateway 当前的 `GET /sessions` 是自身绑定视图。
- `runtime_mode` 与 `robot_mode_lock`、单双臂数相互独立。

## 4. 提交任务

### 4.1 纯仿真和仿真真实

浏览器仍调用 `POST /api/agent/jobs`。以下为 TypeScript 组包示意，变量均来自当前会话和本轮界面。

```ts
const job = {
  sessionID, conversationId, clientRequestID, command, language,
  runtime_mode: session.runtime_mode,
  scene: world.toJSON()
};
```

Gateway 依照已绑定模式分支，核对浏览器提交的画面与现场。转发给 Brain `POST /startTask` 的结构如下。

```ts
const task = {
  browserID, sessionID, clientRequestID, command, language,
  runtime_mode: session.runtime_mode, // sim_truth 或 sim_vision
  scene: liveScene,
  scene_id: liveScene.scene_id,
  scene_version: liveScene.scene_version,
  scene_sub_version: liveScene.scene_sub_version ?? 0,
  sceneDigest: digestOfLiveScene
};
```

Scene、版本和摘要必须取自同一次现场读取。沿用现有 RFC 8785 规范化与 SHA-256 小写十六进制摘要。仿真真实模式仍需要完整信封来定位浏览器、相机和场景，前端不上传截图。浏览器需在线且有可用相机，缺图时任务失败。不要提交 `change_kind: "platform_rebind"`，不要附加真机的图片或臂数字段。

### 4.2 真机

建议浏览器继续使用同一个 jobs 接口，增加以下照片请求体。示例中的图片字符串为占位符。

```json
{
  "sessionID": "session-real-01",
  "conversationId": "conversation-01",
  "clientRequestID": "request-001",
  "runtime_mode": "real",
  "command": "把水瓶放到杯子右侧",
  "language": "zh-CN",
  "camera_id": 5,
  "arms": 1,
  "image_base64": "<本轮原始 RGB 图片文件的纯 Base64>"
}
```

Gateway 先验证用户、浏览器与会话归属，**在要求 scene 和调用 getWorld 之前**进入真机分支。去掉 Gateway 自用的 `conversationId`，补入可信 `browserID`，转发给 Brain `POST /startTask` 的 JSON 如下。

```json
{
  "browserID": "browser-01",
  "sessionID": "session-real-01",
  "clientRequestID": "request-001",
  "runtime_mode": "real",
  "command": "把水瓶放到杯子右侧",
  "language": "zh-CN",
  "camera_id": 5,
  "arms": 1,
  "image_base64": "<本轮原始 RGB 图片文件的纯 Base64>"
}
```

- `camera_id` 必填，非负整数。`arms` 取 1 或 2，默认 1。图片可用 JPEG/PNG，去除 `data:image/...;base64,` 前缀和换行。只发本次拍摄的图片，不复用上一轮图片。
- 不发送 `scene`、版本、`sceneDigest`、`change_kind`、`conversationId` 或任意额外字段。Brain 请求模型拒绝未定义字段。平台 `task_agent` 完整通知不能直接作为这个请求体。
- 三模式通用字段中，`command` 长度为 1～20000，`language` 支持 `zh-CN` / `en-US`。会话与请求编号最长 80，浏览器编号最长 128，仅用英文字母、数字、下划线或短横线。
- 新指令、新照片使用新 `clientRequestID`。网络重试复用同一个 ID 与原始内容。原任务结束前同会话不提交下一条。

## 5. 结果与界面

Brain 接收后返回数值 `taskID`、`state`、`terminal`、`code`。Gateway 负责轮询，浏览器沿用现有 job ID。结果未就绪时 Brain 可返回 HTTP 202。终态读取 `outcome`，不要把 HTTP 200、任务结束或有技能列表显示为运动成功。

视觉规划结果节选如下。

```json
{
  "taskID": 123,
  "sessionID": "session-real-01",
  "runtime_mode": "real",
  "execution_enabled": false,
  "operation_only": true,
  "outcome": "plan_ready",
  "executed": false,
  "dispatchable": false,
  "task_skills": [
    {"skill":"PickAndPlace","step":1,"arm":"arm1","item":2,"target":1,"relation":"right"}
  ],
  "artifacts": [
    {"name":"numbered","url":"/tasks/123/artifacts/numbered"},
    {"name":"preview","url":"/tasks/123/artifacts/preview"}
  ]
}
```

| 信号 | 界面处理 |
|---|---|
| `operation_only=true` | 隐藏编辑、场景布局、问答和执行入口，保留机器人指令与预览 |
| `execution_enabled` | 会话级能力。即使为 true，仍需核对任务本身的执行结果 |
| `plan_ready`、`executed=false` | 显示“规划已生成，未执行”。展示技能列表和预览图，不更新现场、不播放执行轨迹 |
| `clarification_required` | 展示 `question` 或 `reply`，同会话补充，使用新请求 ID |
| `answered` / `scene_updated` / `failed` | 分别按回复、已提交的场景回执、错误信息显示。取消也可返回 answered |

Gateway 作业视图需透传实际存在的 `runtime_mode`、`operation_only`、`execution_enabled`、`executed`、`dispatchable`、`task_skills`、`observation_id`、`visual_placement`、`question`、`error` 和产物信息。旧 `plan` 继续兼容。若 Gateway 沿用文件名列表，按任务号和白名单名称构造代理 URL。

| 新增产物名 | 内容 |
|---|---|
| `rgb` / `numbered` | 本轮 RGB 图、编号图 |
| `objects` | 物体编号与检测框 |
| `placements` | 特殊布局推荐点图，仅有选点时提供 |
| `preview` / `manifest` | 预览命令 JSON、规划清单 |

仅展示本次返回的文件。视觉编号仅在本次 `observation_id` 内有效。核对当前会话和任务归属，禁止将上一轮的点或其他会话的图覆盖当前结果。预览命令不可转成执行请求。

## 6. 常见错误与联调清单

| Brain 信号 | 处理 |
|---|---|
| 400 `runtime_mode_requires_new_session` | 用户切换模式须新建会话 |
| 400 `runtime_input_mismatch` 或字段校验错误 | 核对仿真和照片两种请求体，检查多余字段 |
| 400 `task_scene_digest_or_command_invalid` / `task_scene_identity_invalid` | 重新同步本次现场，检查指令、摘要和版本 |
| 409 `session_browser_not_active` / `task_busy` | 恢复正确会话或等待本轮结束 |
| 409 `idempotency_conflict` | 同一请求 ID 携带了不同内容。先核对旧请求结果 |
| 终态 `failed` | 检查 `error.code` 和 `error.message`。缺少相机、图片无效等有时在后台规划阶段报告 |

建议按以下顺序验收。

1. 旧入口省略模式仍可使用纯仿真。主动切换到仿真真实，核对建会话响应和带 sessionID 的能力查询一致。
2. 同会话错传另一模式，Brain 拒绝且不创建任务。刷新、历史切换、自动重绑后模式不改变。
3. 仿真真实使用有相机的场景完成一次预览。缺图时显示失败，不退回纯仿真。
4. 真机用一张 RGB 图完成规划，确认 Gateway 没有请求仿真现场。重复提交相同请求得到相同 taskID。
5. 特殊布局可打开编号图与点位图。两种视觉模式均保持未执行，未生成场景提交或运动回放。

## 7. 本地代码定位

| 项目文件 | 关注点 |
|---|---|
| WebEditor `editor/src/main.ts` | `createSession`、自动建会话、提交 `/api/agent/jobs` 的请求类型与模式选择 |
| Gateway `local_gateway.py` | `_create_session_under_lock`、自动创建与重绑、`brain_capabilities`、`jobs`、`start_task`、结果收集与 `AGENT_ARTIFACT_NAMES` |
| Brain `src/robot_agent_brain/web/protocol.py` | `SessionRequest`、`StartTask`、`PhotoTask` |
| Brain `src/robot_agent_brain/web/task_store.py` | `activate` 持久化、`matching_request` 一致性与幂等校验 |
| Brain `src/robot_agent_brain/web/service.py` | `runtime_info`、`start`、`execute`、`brain_capabilities` |
| Brain `src/robot_agent_brain/v4/runtime.py` | 视觉取图和预览产物 |

本地核对时，Brain 8507 声明三种模式，默认纯仿真的执行开关关闭。8500 未声明三模式。端口只反映本次部署，正式接入应通过 Gateway 配置选择上游，并按能力响应决定是否开放模式。
