# V4.5 单任务快速规划复测

此目录是仿真 Brain 的离线实验，R3 为原来的方案，R4 为本次改动。正式服务没有导入本目录的入口。两条路径只写预览或待控制端复核的任务，不能将文件接入实际运动控制。原有服务与实验使用不同的端口和会话目录。

## 如何理解输出

| 内容 | 纯仿真 | 仿真真实与真机照片 |
|---|---|---|
| R4 入口 | `TruthPreview` | `CameraReview` |
| R3 对照 | `GroundedPreview` | `PointReview` |
| 输入 | 精简 Scene 对象和对应原图 | 仅相机识别结果、RGB 及手臂状态 |
| 交接 | `commands.preview.json` | `task.review.json` |
| 未定位对象 | 转完整规划 | 保留角色语义，编号为 null，`needs_localization=true` |
| 现场状态 | 模拟空爪回执 | 模拟空爪回执，不因预览改变持物和位置 |

- `policy.py` 使用本地 0.6B 向量与新的分类权重。视觉模式不加载纯仿真的领域分类器。保留矛盾约束检查，取消已有机器人分类后的额外领域猜测。
- `slots.py` 使用同一次 Stanza 依存解析区分礼貌性主语、动作受事与参照物。同类第二件物品可用 `different_from=source` 表达，不能让两个角色共用一个 ID。只见到一个实例时不会由此推出它是缺失角色。
- `runner.py` 保持场景来源和请求幂等检查。纯仿真的推荐放置点只尝试一次。点位无效、缺失或模型服务异常时，已有任务仍保留，点位为空。不会给放置点做支撑范围或图案质量打分。图像版本失效和开口状态不确定仍会阻止不可靠的单任务交接。
- `bench.py` 按固定顺序打乱场景，每个版本使用独立会话。第一次成功后以原请求重复读取，核验文件结果相同且不再调用分类。评分在生成文件后完成，标签和批次编号不参与推理。
- `report.py` 从原始文件复读命令，分别统计交接语义、编号与离线标注一致性、待定位角色和疑点。绝对路径引用原始图片。迁移到另一台设备前要先映射这些目录。

## 复现

在 Brain 仓库根目录使用已准备好的 `robot_agent_integ` 环境。以下路径引用本机冻结数据。Q 必须独立于所有历史目录。复现实验可以沿用已有 Q 选择新标签，禁止用旧标签覆盖已有证据。

```bash
export V="$PWD/scripts/fusion/v45"
export M="$V/grounding"
export F="$M/fast"
export R="$PWD/var/fusion-v45/20261226-225315"
export STANZA45_HOME="$R/stanza"
export T="$PWD/var/fusion-v45/20261226-234132"
export HISTORY="$PWD/var/fusion-v45/20261227-002752"
export Q="$PWD/var/fusion-v45/20261227-024612"
export PYTHONPATH="$V:$PWD/src:$PWD/scripts/fusion"
export OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=1
export TRANSFER_ENDPOINT=8150 PYTHONDONTWRITEBYTECODE=1
export V45_TEST_ROOT="$Q/runtime"
```

已有 Q 包含冻结的对象表和权重，无需重新生成。新建目录时按下列顺序准备。分类训练依赖 V4.5 的历史向量缓存和先前的场景文件。

```bash
python -m grounding.fast.data
bash "$M/with_model.sh" embed python -m grounding.fast.fit
python -m grounding.fast.tables
```

可先跑少量场景验证依赖。每个标签保存代码哈希和逐条结果，重新运行会核查已有记录并跳过完成项。每次启动只占用本轮的本地 8150 和 8157，脚本退出时回收进程。若 GPU 可用显存不足，选择 cpu 后端。用于直接比较的正反两轮图像服务应使用同一种硬件。

```bash
bash "$F/run_pairs.sh" gpu repeat_a original new checks fresh
bash "$F/run_pairs.sh" gpu repeat_b original new checks fresh --reverse
bash "$F/run_pairs.sh" cpu final stress blind hard interference
bash "$M/with_model.sh" embed python -m grounding.fast.audit final
```

若视觉服务暂不可用，已有先期测量的项目可以对 `bench.py` 使用 `--no-vlm` 暂缓需要图像服务的配对，之后用同标签不加此参数补齐。此开关不改变参数提取与判定逻辑。性能统计在两个版本上均实际调用 JEV 和 Stanza，视觉点位与必要开合核验也需真实请求。

```bash
python -m grounding.fast.report repeat_a repeat_b gpu
```

汇总要求本轮负例结果 `final` 和历史两次诊断 `first`、`verified` 均可读取。汇总输出会更新所选 Q 的报告，若要保留原报告，应使用独立 Q 的副本。调用 `export.mjs` 可从 `analysis/tables.json` 重建工作簿，需要可解析的 `@oai/artifact-tool`。不上传图片，不提交代码。

### 复现本轮统计

本轮归档已保留两版正序配对 `paired` 和反序配对 `back`，局部视觉服务使用 CPU。此前中断的场景及恢复清单在 `analysis/*interruption.json`。以下命令只重建统计和工作簿，不启动模型。

```bash
python -m grounding.fast.report paired back cpu
deps="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
"$deps/bin/node" --preserve-symlinks-main --max-old-space-size=6000 "$Q/runtime/xls/export.mjs"
```

正序的交接判定用于统计成功率。平均耗时取正反两轮所有请求，包含返回完整规划入口前的等待。工作簿的抓放记录按题目与模式一一配对，另列首次与反序用时。复杂指令按最终有无错误生成单任务文件判分，可分别筛选初筛和最终结果。

## 评分与限制

- 普通任务 100 条原题与 100 条新题各含 80 条中文和 20 条英文。新题包含前 60 条、24 条复核和冻结后 16 条。分别保存本轮和旧版结果，绝不以复测替换首测。
- 复杂与干扰语句 174 条。进入填参只代表初筛通过。若最终错误生成一条单任务文件，记为误放行。
- 独立静态压力检查覆盖 239 条历史指令。仅检查能否形成参数，不计入场景复测的分母。
- 计时不包含相机首轮建图、交回完整流程后的推理或控制端执行。没有把缺失物体登记为已定位。不用点位美观程度、框内比例或者可达性判分。
- 预览与控制端实际执行分开。分析文件中 `executed=false` 和 `dispatchable=false`，无 `commands.json` 下发文件。
