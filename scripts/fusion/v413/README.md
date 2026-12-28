# V4.13 身份关联复测

在 R1 仓库根目录运行。需要能加载 Brain、Stanza 和 v412 实验依赖的 Python 环境。参考交付批次为 `var/fusion-v413/20261228-205722`。控制回执均为模拟事件。此处没有运动下发或服务切换。

## 重现同输入对照

先复制实验目录到新的工作目录，保留首测、视觉输出、标注与旧算法快照。路径指向本机已有照片库和 V4.5 标注。以下命令在新目录生成回放结果，不向模型发送请求。

```bash
export PYTHONPATH="$PWD/src:$PWD:$PWD/var/integration-r1/20261228-0047/stack/stanza"
old=var/fusion-v412/20261228-192052
run=$(mktemp -d var/fusion-v413/replay.XXXXXXXX)
cp -a var/fusion-v413/20261228-205722/. "$run/"
v=scripts/fusion/v413
python scripts/fusion/v412/visual_replay.py "$run"
python "$v/trials.py" "$run"
python "$v/feedback.py" "$run"
python "$v/compare.py" "$run"
python "$v/report.py" "$run" "$old"
python "$v/evidence.py" "$run"
python "$v/contracts.py" "$run" "$old"
```

`compare.py` 对每一组单独建图。无服务地址时只使用已归档的复核结果，缺失时只记录是否会触发。A 使用 baseline/world，B 和 C 依次替换历史谓词，D 替换关联模块，E 使用当前状态写入逻辑，F 最后注入真实模型的建议。每一方案本地重复三次。脚本不会读取标注来决策。首次改进前输出在 baseline/first-review，回放报告需要保留该目录。

## 新批次与评分

先固定照片对、主体名称和两帧中心，`freeze.py` 生成不可覆盖的哈希清单。新照片清单使用 `new/list.json`，每行锚点使用 `new/anchor.txt` 的格式。重复使用既有照片对时不要重冻。独立新批次需与历史重放目录隔离。

`capture.py RUN MODEL_URL` 仅采集未完成的帧。选项 `--original` 单独重测原 20 张图，`--repair` 仅在失败后进行截断补测。使用 `sheets.py RUN` 查看局部编号，再记录 `new/checked.txt` 和 `refresh/checked.txt`。编号 0 代表缺框。`landmarks.json` 只描述旧模型的冻结编号，换用新感知结果时不沿用旧局部编号。运行 `compare.py RUN MODEL_URL` 才会对满足条件且无复核归档的任务发起真实请求。仅在服务允许且空闲时串行测试。

`report.py` 针对本次已核验批次，直接引用旧归档回放、全量测试 XML 和本次逐图检查结论。其他批次需另做审阅，不能当作全量新测。Excel 由 `workbook.mjs RUN` 根据报告数据导出，需可解析 `@oai/artifact-tool` 的 Node.js 环境。控制端从交付包内的 `world_graph_v413.md` 开始对接。
