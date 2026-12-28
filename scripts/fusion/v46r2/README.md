# 纯仿真单步编辑快路 · V4.6 第二轮

这里是离线实验入口。运行时从 V4.6 继承会话门禁、机器人分支、编辑权限、SceneEditor 和提交台账。所有写入仅在 `F` 下进行。控制器关闭，机器人分支只生成预览。正式服务没有依赖此目录。

## 改动范围

| 位置 | 职责 |
|---|---|
| [train_r2.py](train_r2.py) | 对独立新增和连续动作、短句改色和物体替换增加中英文对照训练。只更新编辑分类头 |
| [roles_r2.py](roles_r2.py) | 在已确定的操作内提取角色、属性、位置、初始状态。未解释的条件和不完整的指代交回原流程 |
| [fastedit_r2.py](fastedit_r2.py) | 绑定已有实例时按需查支撑面，在临时预览和提交时检验新容器为空、目标位于指定区域 |
| [locked_r2.py](locked_r2.py) | 校验原实验、权重、分类器、场景和主要测试集的冻结记录 |
| [try_edit.py](try_edit.py) | 每次启动一个独立会话，按参数顺序输入多轮指令 |
| [session_pairs.py](session_pairs.py) | 用相同的句子和初始场景交错运行新旧版，检查重复请求、回执、场景连续与禁止执行 |
| [score_pairs.py](score_pairs.py) 和 [trace_audit.py](trace_audit.py) | 在模型运行后，从实际场景、命令和模型原始响应中做独立核对 |
| [attribution.py](attribution.py) | 锁定相同向量与依存结果，交叉比较两版编辑分类头与参数处理 |
| [variant_check.py](variant_check.py) | 用三组单轮数据交叉重放两版分类头和两版参数处理，比较每一项对可用率的贡献 |
| [support_probe.py](support_probe.py) | 对没有默认桌面的历史平台单独核对实例绑定、显式桌面要求和同类歧义 |
| [repeatability.py](repeatability.py) | 模块独立计时，同一批打乱顺序重复三轮 |
| [test_revision.py](test_revision.py) | 权限、语义边界、状态证明及历史行为的回归断言 |

模型负责领域与操作判定。Python 只在选中的编辑操作内读取属性和关系，复用句法及 OLS 词表，保留明确授权与作用范围校验。独立的“先、再”只允许修饰有完整目标的单次新增。新增“空”指场景内没有其他实例挂接、支撑在其中或穿入该容器。无法从 Scene 证明液面或容器内部材质。显式要求桌面时仍检查支撑，其余已有物体可在非桌面平台上绑定。

新旧分类共用相同的 0.6B 向量模型，每条独立指令只计算一次向量，Stanza 与向量请求并行。编辑领域分差至少 0.18，新增和改色分差至少 0.14，删除至少 0.25。分差是首选和次选的评分差。单对象新增、删除、改色以外的操作沿用 C+D。“移到、挪到”默认编辑，“放到、放进”和明确指定机械臂的搬运走机器人。存在未确认操作或待答疑问时复用原会话门禁。

## 在该工作区试用

从 `robot_agent_brain` 仓库根目录启动。每个终端先在 Bash 中执行以下两行。

```bash
export F="$PWD/var/fusion-v46/20261227-132002-r2"
source scripts/fusion/v46r2/env.sh
```

分别在两个独立终端启动临时模型服务。脚本先检查端口和显存，有冲突时退出，不会停止已有服务。第一个使用 CPU 的 8160，第二个使用 GPU 的 8167。正式端口不会被替换。

```bash
bash "$L/serve.sh" embed
```

```bash
bash "$L/serve.sh" planner
```

待服务就绪后在第三个终端试用。每个参数代表一轮，未传场景时从空场景开始。输出目录在 `$F/playground/` 下。结束时只需关闭本次启动的两个临时服务。

```bash
python "$X/try_edit.py" '先添加一个空托盘' '在托盘的左边增加一个番茄' '把它改成蓝色'
python "$X/try_edit.py" --scene "$F/inputs/scenes/table.json" '请在桌子右边加个苹果'
```

本次实测第一组的三轮依次为编辑快路、完整流程、完整流程。临时场景先新增托盘 8，第二轮未从可新增资产名中匹配到“番茄”，交回完整流程并新增物体 9，第三轮用指代修改 9 的颜色。第二组只走编辑快路。两组均没有下发控制端。

`--new-task-at 2` 显式把第二条作为新任务，不解除执行状态或持物约束。各次调用创建独立的本地会话。可直接使用原版 `$L/walkthrough46.py` 对照，原版使用的分类权重保持不变。

## 从基线重新跑一轮

原始 V4.6 实验目录为 `var/fusion-v46/20261227-031319`，依赖对应的 V4.5、浏览器原始现场、OLS 资产库、Stanza 模型和本地推理权重。重跑请另选目录，以免覆盖原证据。新目录中的原始语料和权重来自原冻结版本。新运行从已修正的变量初始化顺序开始，故源文件哈希与首次冻结记录存在这项差异。

```bash
export F="$PWD/var/fusion-v46/$(date +%Y%m%d-%H%M%S)-r2"
source scripts/fusion/v46r2/env.sh
bash "$X/setup.sh"
```

用新的 `F` 启动同样两个临时服务，然后按顺序运行。重复启动已完成的对照测试会验证签名后跳过已有记录。训练与首次冻结在空目录只执行一次。

```bash
python "$X/train_r2.py"
python "$X/development.py"
python "$X/holdout.py"
python "$X/locked_r2.py"
python "$X/paired_modules.py"
python "$X/attribution.py"
python "$X/boundary_probes.py"
python "$X/spoken_cases.py"
python "$X/session_pairs.py" fresh continuation edits ols memory supplement
python "$X/score_pairs.py" fresh edits ols supplement
python "$X/trace_audit.py"
python "$X/instance_probe.py"
python "$X/variant_check.py"
python "$X/support_probe.py"
python "$X/receipt_audit.py"
python "$X/repeatability.py"
python "$X/offline_records.py"
python -m pytest -q -p no:cacheprovider "$X/test_revision.py" --junitxml="$F/regression/revision.xml"
python -m pytest -q -p no:cacheprovider "$L"/test_*46.py --junitxml="$F/regression/isolated.xml"
bash "$X/related.sh"
python "$X/pool_results.py"
python "$X/measurement_tables.py"
```

`round2/audit/all.json` 是逐条合并结果，`report.json` 是数值汇总。生成工作簿需要本机的 `@oai/artifact-tool` 运行环境。

```bash
export DEPS="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
mkdir -p "$F/round2/book"
test -L "$F/round2/book/node_modules" || ln -s "$DEPS/node_modules" "$F/round2/book/node_modules"
cp "$X/results.mjs" "$F/round2/book/"
"$DEPS/bin/node" "$F/round2/book/results.mjs"
```

## 核对结果

- `round2/{old,new}/history/records` 保存每轮历史指令在当时现场的预检。该口径不执行回退，也不计算历史控制耗时。
- `round2/{old,new}/continuation/records` 从各历史组的第一轮开始执行到最后一条候选。机器人只生成预览，下一轮可能与原记录的执行后现场不同。
- `round2/{old,new}/{fresh,edits,supplement,memory,ols}/records` 提供原文、前后现场、动作摘要、提交情况和独立重复请求核对。模型原始响应按调用编号保存到同版 `runtime/traces`。
- 每个受理项必须核对实际变化或任务文件。历史场景只允许分配器产生的新增 ID 差异。区域看包围盒，位置和中心距按 2 mm 容差，支撑按 1 mm 容差。已有物体位移只接受平移，重新序列化时容许 1e-12 的旋转与缩放数值舍入。
- 快路有效命中率以全部可比指令为分母，快路受理正确率只看直接接手的请求，完整结果另含 C+D 回退。干扰指令只验收退出行为。性能数据来自本机临时实验，不包含前端网络和控制器运动。

