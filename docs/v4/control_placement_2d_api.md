# 二维点位交接草案

本版只发布预览。无论控制配置如何，包含未支持点位的整段均不下发。消费方只读取已有 manifest.json 的完整目录。缺图、点数不符、越界、缺成员、重复像素和可确认的占用问题会留下诊断。允许一次附具体错误的修正。支撑区域不可确认时停止。没有图案相似度门槛。

```json
{
  "executed": false,
  "dispatchable": false,
  "commands": [{
    "command_id":"1", "source_step":1, "skill_name":"PickAndPlace", "arm":"arm1", "depends_on":[],
    "parameters":{
      "PickUp":{"target":7},
      "PlaceOn":{"target":3,"placement_2d":{
        "camera_id":5, "observation_id":"obs-001", "image_sha256":"原图摘要",
        "point_xy":[640,220], "pixel_xy":[819,158],
        "coordinate_system":"image_normalized_1000", "image_size":[1280,720]
      }}
    }
  }]
}
```

原点为原图左上角。横向向右，纵向向下。归一化坐标闭区间为 0 到 1000，像素值为 round(坐标 × (轴像素数 − 1) / 1000)。target 需回查同目录 objects.json。纯仿真投影预览使用 Scene ID，视觉预览使用当帧局部编号。编号图为 numbered.png，建议搬运顺序和目标点保存在 placement_order.json，标注结果为 placements.png。单独的布局请求由 VLM 一次选出支撑面、成员和点位。Python 按 placements 数组顺序编译技能到 compiled_skills.json，并将点位按成员编号绑定到预览命令。若已有跨步骤任务图则保留既有依赖和技能顺序。点位修正锁定有效的成员集合与支撑面，禁止在修正时偷换对象或转为普通指令。

后续控制端需要正式协商字段、读取同帧深度及标定、匹配实体、验证支撑与姿态、求解 IK、检查碰撞并返回执行证据。当前文件名为 commands.preview.json，不要重命名为可执行命令。
