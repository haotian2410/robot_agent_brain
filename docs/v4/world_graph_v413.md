# V4.13 物体身份与位置回写

沿用 [状态图 API](world_graph_api.md) 的路径、授权和事件格式。[轻量 Task](task_handoff_api.md) 的字段不变。纯仿真继续从 Scene 读取。两种视觉模式只生成预览和模拟交接。

## 控制端需要做什么

1. 按稳定的 `entity_id` 提交 `grasp_confirmed`、`navigation_confirmed` 和 `placement_confirmed`。放置回执包含目标实体、关系和已知的三维位置。没有框也能登记。历史目标、持物及放置前位置均可查询。
2. 拿到新画面后，通过 `POST /worlds/{world_id}/observations` 提交完整帧。只有控制端已核实同一物体时，才给该行同时填写新 `local_id` 和原 `entity_id`。不确定时省略稳定编号。请求体中的 `source` 必须与令牌匹配，不能用 `reuse` 表达新绑定。
3. 以返回的 `bindings` 核对编号。无绑定时查看 `robots[robot_id].pending`。确认后用**新观测号和最新版本**再提交。重复事件复用原始请求，遇到版本冲突先获取增量事件。不得重放运动。
4. 错误身份、真实位置或颜色应通过 `entity_corrected` 显式更正。重复绑定、已删除编号、跨机器人占用、与抓持矛盾的位置都会被拒绝。普通视觉不能撤销已确认的放置结果。外部移动监控未接入。

### 新画面中绑定已核实物体

以下示例假设实体 7 已确认放在实体 12 上。观测请求本身不会生成新放置回执。局部编号与稳定 ID 不必相同。

```json
{
  "event_id": "obs-at-destination-2",
  "event_type": "observation",
  "source": "control",
  "robot_id": "robot-01",
  "base_revision": 37,
  "changes": {
    "camera_id": 1,
    "observation_id": "at-destination-2",
    "objects": [
      {"local_id": 2, "entity_id": 7, "kind": "container", "label": "容器", "bbox_2d": [480, 405, 541, 545]},
      {"local_id": 5, "entity_id": 12, "kind": "shelf", "label": "货架", "bbox_2d": [92, 113, 900, 930]}
    ]
  }
}
```

该例返回的绑定应为 `{"2":7,"5":12}`。若实体 7 的稳定类别为 `drink`，本次记录保留 `kind=drink`，同时写入 `observed_kind=container`。新画面中的二维坐标只对同一机器人当前观测有效。导航或视角变更后必须提交事件使旧视图失效。只有放置回执时，不能拿 `last_observation` 中的历史框继续选点。

## 读取身份和证据

| 快照中的可选字段 | 含义 |
|---|---|
| `kind`、`label`、`aliases` | 稳定类别、名称和核实过的别名。显式纠正可修改类别。调用者提供别名时应事先核实。 |
| `observed_kind`、`observed_label`、`observed_color` | 最后关联的观测原值。未绑定检测保存在对应机器人的待核验记录中。 |
| `color_conflict` | 历史颜色和新观测不一致。颜色只用于指令筛选，存在冲突时不得据此锁定实例。可通过纠正事件写入核实后的 `attributes.color`。旧 `appearance` 输入兼容，身份匹配忽略它。 |
| `identity_source` | 身份依据，包括 `control`、`correction`、`visual`、`visual_review`、`unknown`。控制确认后再次看到同一物体，查看 `association_reason` 了解本帧的绑定理由。 |
| `location_source`、`mechanism_source` | 物理位置和机构状态分别记录来源。确认持物、放置、控制观测位置、显式纠正与开合回执优先于视觉。 |
| `association_reason` | `control_binding`、`retained_view`、`unique_geometry`、`same_frame_pose`、`confirmed_support`、`visual_review`、`new_entity`。|
| `identity_candidates` | 关联时的候选稳定 ID。未绑定时看 `pending[].candidates`、`detection` 和 `reviewed`。候选不等于已确认。|

## 关联与复核边界

先保留已核实绑定，再用共享的中英文名称索引查找相容类别。以同一有效视角的交并比、中心偏移、尺寸比和同坐标系三维距离进行双向比较。初选后检查已绑定的支撑物。两侧最佳和次佳分数差不足时暂缓，不以颜色或采样 RGB 决胜。三维位置使用 4 cm 的同坐标系容差。类别粗细发生变化时只建立候选，不凭词面重合确认身份。

Brain 任务入口在准备观测时检查任务是否涉及待核验物体。新旧局部图和运动证据一并交给现有 Qwen。每任务至多一次，不自动重试。单批最多 12 个历史实体和 12 个当前检测，重复候选共用局部图，某行的候选无法整体放入时跳过该行。缺少历史图、返回编号越界、重复、冲突或复核不确定时，不凭猜测补 ID。当前任务未触发复核的候选可在原帧后续任务中核验。单独提交观测不会调用模型。

关联提交前再次校验版本、持物及候选。历史状态以原始事件为准，旧版快照缺少来源时按提交顺序恢复，有歧义的证据保留未知。推理在写事务外执行。普通未知目标可继续传递语义和 `needs_localization`，无法确定的特定历史实例请求澄清。已确认但离开视野的实体可按稳定 ID 寻找。

### 局部复核后的冲突处理

`pending[].conflicts` 是可选的证据记录，键为候选稳定 ID 的字符串形式。保留这些证据可在同一张照片后续被任务引用时检查原来的视角。只在同一有效视角比较画面位置。控制端明确核实的绑定走原接口，优先于局部图判断。

| `pending[].reason` | 后续处理 |
|---|---|
| `identity_unconfirmed` | 暂未确认。查看 `reviewed` 判断是否已尝试复核。|
| `partial_extent` | 两框近乎包含但尺度差异大，须确认局部和整件物体的关系。|
| `competing_geometry` | 另一个候选位置明显更吻合。不能用该结果自动改绑到另一物体。|
| `ambiguous_peers` | 多个同类物体共同竞争且只确认了部分对应关系。需定位或回写明确编号。|

控制端若仅有三维放置结果，直接回写放置回执即可。获得可靠像素定位后再提交带有稳定编号的观测。定位过程中即使名称、颜色变化，也不需要新建同一物体。
