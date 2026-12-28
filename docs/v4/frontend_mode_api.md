# 前端会话与离线照片

R1 整合版默认启用[视觉状态图](world_graph_v414.md)。GET /brainCapabilities?sessionID=会话编号 可核对生效模式。real 无图请求需显式传 graph_only=true 并省略 image_base64。sim_vision 可用同一字段跳过截图，仍需场景版本和摘要。

POST /sessions 创建会话。旧客户端省略 runtime_mode 时使用 sim_truth。恢复会话时提供原 sessionID，模式必须相同。更换模式时新建会话。

```json
{"browserID":"experiment","runtime_mode":"real"}
```

GET /brainCapabilities?sessionID=会话编号 查询能力。GET /sessions、会话状态与 GET /queryTaskResult?taskID=任务号 返回 runtime_mode 和 execution_enabled。未指定会话查询能力时显示默认模式。视觉会话的 execution_protocols 为空。

POST /startTask 的 sim_truth、sim_vision 继续接收浏览器原有场景信封、版本与摘要。sim_vision 要求对应浏览器在线且有有效相机，缺图不会退回真值。real 发送以下结构，替换示例中的会话编号和图片内容。

```json
{"browserID":"experiment","sessionID":"会话编号","clientRequestID":"trial-001","runtime_mode":"real","command":"把杯子放到托盘上","camera_id":5,"arms":1,"image_base64":"原始RGB图片文件的Base64"}
```

同会话同 clientRequestID 同内容返回原 taskID。两种视觉模式均不触发设备动作。plan_ready 只说明计划可查看。取结果前可轮询 GET /queryTaskState?taskID=任务号。

## 本地照片和平台通知

在 Brain 根目录使用已安装依赖的环境。输出目录必须尚不存在。模型默认为本机 8080，按需覆盖 --model 和 --base-url。

```bash
PYTHONPATH=src python -m robot_agent_brain.v4 --image /path/rgb.jpg --camera-id 5 --task "把瓶子拿起来" --arms 1 --output var/photo-001
PYTHONPATH=src python -m robot_agent_brain.v4 --event /path/task_agent.json --camera-id 5 --output var/event-001
PYTHONPATH=src python -m robot_agent_brain.v4 --mode sim_vision --image /path/sim.png --camera-id 5 --task "把物品排成两列" --output var/sim-001
```

通知采用 data.task_description 和 data.images 中指定 id 的 rgb.data_base64。多相机需要显式选择。此入口只读取文件，未注册平台回调。每次推理应使用新的输出目录。
