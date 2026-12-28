# Brain V4.14 · 用户触发与整批交接

R1 的 preview 与 execution 配置只要加载 semantic_bundle，两种视觉模式就默认使用 V4.14。HTTP 主进程和任务工作进程从同一配置选择路径，数据库位于 output_dir/camera-memory。旧会话首次使用该版本时，需要首帧建立状态图。旧视觉编号不直接转换成稳定 ID。

|配置|真机身份范围|仿真真实身份范围|控制端 HTTP 读写|
|---|---|---|---|
|R1 默认|单会话，重启恢复|场景会话与代次|关闭，Gateway 无需新凭证|
|显式 world_config|授权工作区，跨会话|场景会话与代次|开启，须配置独立令牌|
|无 world_config 且 camera_graph_enabled=false|旧 R1 逐帧路径|旧 R1 逐帧路径|关闭|

显式 world_config 优先，配置方法见[共享图接口](world_graph_api.md)。这种部署下，Gateway 也必须携带 brain_token。私有文件省略 graph_first 时默认 true，显式 false 才兼容 V4.13 逐帧及旧选点回调。切换配置需要重启相应 Brain 实例。旧 legacy 配置没有 semantic_bundle 或 world_config，仍走原入口。纯仿真不读取相机图。OLS 快捷指令保持独立，私有工作区仍禁止仿真真实下发。

用 GET /brainCapabilities?sessionID=会话编号 检查 graph_first、graph_scope、world_api、placement_callback。任务结果的 perception 为 graph_only 时从图规划，global 为全局建图，local 为局部更新，reuse 为复用同一视野，current_view 为验证当前帧后选点。light_task 表明是否使用语义快路。缺少可信空手反馈时进入完整规划，不能将未提供持物证据解释为空手。

普通会话不共享实物状态，适合单会话离线规划。跨对话连续使用真实现场、接收控制端反馈时应部署授权工作区。场景重置且版本未回退时，请显式更新 scene_generation 或开启新会话。未接控制反馈时，现场发生变化后请新开会话重新建图。

## 新用户请求

1. 读取共享图快照和本会话最近八次目标。新任务可以跳过会话上下文，不能清空真实持物。控制回执按机器人、请求、命令和最终效果归属，执行失败或只有抓取记录都不构成抓放完成。已完成目标仍可供指代。
2. 空图有照片时盘点。已有可信状态时优先按稳定 ID 规划，离开视野保留 ID 和 needs_localization。没有可靠实例时普通目标使用空 ID 与 target_semantics，特定实例无法确认时澄清。需要当前方位或特定身份核验才按需读取一次画面并重新绑定。graph_only=true 显式禁止取图，真机此时不传 image_base64。仿真真实仍需 scene 与 sceneDigest 校验。
3. 一次交接完整的 world_task/1 命令列表。跨区搬运仍为 PickAndPlace，持有时为 PlaceOn。只有当前有效视野支持选点时才附 placement_2d。图已建立的情况下，相机和原图哈希须与有效观测一致。前序技能会移动参照物或打开目标机构时延后整组选点。看不到目标、图像变化或无点可用时，保留 description、placement_mode=visual、needs_placement=true 和已有约束，不附旧点。稳定 ID、语义与定位标志按原契约传递。
4. 只保存预测与交接文件。两种视觉模式均 executed=false、dispatchable=false。本轮没有启用真实通信下发。

## 控制端执行期间

收到任务后，按 world_id 和 entity_id 从 GET /worlds/{id}/entities 读取状态。自行完成导航、找物、更新观测、确定落点及执行。POST /worlds/{id}/placement 在此模式返回 409 placement_request_disabled。不要轮询此接口，也不需要回调大脑安排下一步。

通过 POST /worlds/{id}/observations 写入已定位的实例。通过 POST /worlds/{id}/events 写入 grasp_confirmed、navigation_confirmed、placement_confirmed、mechanism_confirmed 或 execution_failed。请带上 robot_id、request_id 和 command_id 关联原命令，event_id 唯一、base_revision 对应提交前版本。重复请求原样重送，版本冲突先读取最新图再核对尚未写入的变化，禁止重放动作。导航后旧像素失效。历史位置仍可读。失败只保留已确认的实际效果。

接口处理只做授权、校验、身份关联、持久化和回执，不唤醒规划器或视觉模型。用户发来新消息时才再次规划。没有外部动态监控，实际变化依赖控制端及时准确地回写。缺失回执时不得假定动作完成。

## 离线联调

交付包 control_examples 中 task.handoff.json 是目标不可见时的第一批任务，events.json 含初始观测和各轮回写，return.json 是下一次用户要求放回原处的任务。visible.json 和 changed.json 分别展示当前帧有效与变化时的整组放置交接。样例使用模拟反馈和测试机器人标识，接入时应替换为授权上下文。沿用原版状态图和任务 JSON Schema，新增行为无需改动必填字段。
