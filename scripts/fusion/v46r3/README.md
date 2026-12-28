# V4.6 R3 · 纯仿真单步编辑实验

实验入口在 `scripts/fusion/v46r3`。所有场景都在独立目录中运行。自然语言机器人操作只生成预览，未接入控制器。生产服务、原始测试数据、前端及其他运行模式保持原状。

本机成套结果位于 [20261227-160442-guard-r3](../../../var/fusion-v46/20261227-160442-guard-r3/report.md)。以下命令从 `robot_agent_brain` 根目录执行，使用本机现成的环境、OLS、历史记录和模型。

## 规则与边界

1. 会话先核对模式、现场版本、租约、持物状态及待恢复目标。独立请求由一个向量分发给领域、机器人和编辑三个分类头。只有编辑头重新训练，原有领域和机器人分类头保持冻结。
2. 当前领域为编辑时，编辑头可选新增、删除、改色、移动和回退。领域最小分差 0.18，删除分差至少 0.25，其余候选至少 0.14。动作授权仍由既有 Brain 执行。
3. [语义处理](roles_r3.py)为一轮指令建立一个对象与修饰条件记录。先匹配 OLS 实体名称，剩余词再用于颜色、位置、数量和度量。用 Stanza 依存信息与当前操作的参数边界区分角色。未消费的条件、否定、复合操作和历史指代会退出快路。没有按物品名称、测试编号或固定对象 ID 改写规划结果。
4. [动作编译](fastedit_r3.py)将单目标移动转换为已有的 `move_relative` 或 `translate`，沿用 SceneEditor 检查支撑、可放位置和碰撞。待移物必须独立、位于工作面上且没有附属负载。明确要求机器人移动、普通“放到／放进”以及布局仍遵循原领域约定。
5. [度量](metrics_r3.py)与[几何验证](geometry_r3.py)保留明确的世界系 XY、单位、方向与偏移证据。世界坐标对应物体旋转后水平包围盒中心，Z 由支撑面确定。可用 `世界坐标 X=8厘米，Y=-4厘米` 或 `world (80,-40) mm`。不猜缺失的轴、坐标系或单位。明确要求中心距和边缘净距时分别验证。单独的 XY 证据只存在于当前实验的执行上下文和记录，原正式协议没有新增字段。因此不要只把实验中的 `SceneEditPlan` 单独拿去执行。
6. [提交前核验](guard_r3.py)跨越了快路和 C+D 回退边界。若缺乏旧颜色证据、排除对象、明确位置或空容器依据，阻止不符合条件的临时写入。旧版权限核验仍生效，OLS 明确不可改色的对象不能写入颜色。确认“空”仅基于仿真可核验的几何与支撑关系。
7. 快路不通过时可在执行前进入一次旧流程。该流程产生的多轮指代、长程任务及模型回答仍有自身局限。试验中的错误率只适用于本次测量，详见报告。

## 本机试用

在新终端准备一个目录，取用已经冻结的分类器。以下操作会检查上一版归档的 SHA256，并将需要的实验快照复制到新目录。不要用报告目录当作新的实验工作目录。

```bash
export F="$PWD/var/fusion-v46/$(date +%Y%m%d-%H%M%S)-r3"
source scripts/fusion/v46r3/env.sh
bash "$X/setup.sh"
export PRIOR="$PWD/var/fusion-v46/20261227-160442-guard-r3"
cp -p "$PRIOR"/round3/training/* "$F/round3/training/"
cp -p "$PRIOR/round3/lock.json" "$F/round3/"
python -c 'from lock_r3 import checked; print(checked())'
printf 'export F=%q\n' "$F"
```

在两个独立终端分别复制上面打印的 `export F=...`，进入同一仓库并执行 `source scripts/fusion/v46r3/env.sh`。随后分别启动两个仅监听本机的临时服务。

```bash
bash "$L/serve.sh" embed
```

```bash
bash "$L/serve.sh" planner
```

第一个用 CPU 提供 8160 向量服务。第二个用 GPU 提供 8167 完整规划。启动脚本会检查端口，GPU 服务也会检查可用显存。实验结束后在各自终端用 Ctrl+C 关闭本次启动的服务。不要停止已经存在的用户进程。

回到准备目录的终端。每一个带引号的参数对应一轮输入。下面的例子先新增，再移动，再用代词改色。

```bash
python "$X/try_edit.py" '在桌子左边加一个梨' '把梨挪到桌子右边' '把它改成绿色'
python "$X/try_edit.py" --scene "$F/inputs/scenes/table.json" '在世界坐标 X=10厘米、Y=-6厘米处添加一个柠檬'
```

可用 `--new-task-at 2` 让第二条显式开启新任务。每次运行都在 `$F/playground` 下生成独立会话，命令会打印目录。查看 `summary.json`、分轮记录、规划轨迹和发布前后的场景即可核对结果。原始场景只读。

## 重复评测

在有两个临时推理服务、已完成准备的新环境中，先固定数据集。若目标是从头训练，可在执行 `setup.sh` 后跳过上面的分类器复制步骤，先运行 `python "$X/train_r3.py"` 和 `python "$X/lock_r3.py"`。拟合和冻结只在全新目录进行一次。

```bash
python "$X/speech_r3.py"
python "$X/cases_r3.py"
python "$X/run_r3.py" history robot probes edits supplement fresh ols continuation memory
python "$X/run_r3.py" contrast spoken cautions transitions
python "$X/assess_r3.py" history robot probes edits supplement fresh ols continuation memory contrast spoken cautions transitions
python "$X/identify_r3.py"
python "$X/invariance_r3.py"
bash "$X/regression.sh"
python "$X/timing_r3.py"
python "$X/robot_order_r3.py"
python "$X/validation_r3.py"
python "$X/effects_r3.py"
python "$X/collect_r3.py"
bash "$X/book.sh"
```

重复运行 `run_r3.py` 会核对记录签名并继续尚未完成的输入。两版交替执行，每轮核对相同请求重复提交、事务回执、场景版本和执行权限。统计脚本不参与规划。目录中的 `round2/old` 存 R2，`round2/new` 存 R3。保留这个子目录名称是为了复用既有记录格式。只有顶层报告和 `round3/audit` 才是本轮统计。涉及完整规划时，模型输出、重试和耗时可随推理环境变化。

### 复验与证据

[首测记录](../../../var/fusion-v46/20261227-150555-r3/round3/audit/draft-summary.json)和[复验报告](../../../var/fusion-v46/20261227-160442-guard-r3/report.md)分别保留。首测后仅修改条件归属和提交核验。编辑分类器、原始场景和打分依据保持不变。强制互换分类头与参数提取器只用于归因。附加的 ID 改写和列表逆序测试使用已录制的分类与分词，单独检验绑定及预览。

复验时通过 `recheck_r3.py copy` 核对首测并保留 R2 的已签名记录，`run_r3.py --repeat-new` 只重跑 R3，`recheck_r3.py compare` 逐条确认输入、基准记录及会话隔离。可调用 `python "$X/replay_guard_r3.py" "$FIRST"` 对原来被阻止的提交做固定输出验证，`FIRST` 指首测目录。常规从空目录复测直接运行上面的完整命令，无需导入历史版本。统计完成后可运行 `python "$X/collect_r3.py" --draft` 和 `python "$X/publish_r3.py" --draft` 得到当次数据摘要。最终文字报告还读取人工核对的 `round3/review.json`。复测时应根据当次实际结果撰写这份说明。Excel 的生成需要本机内置的 Node 与 artifact-tool 运行环境。

同一请求 ID 的幂等重放不得二次修改场景。用户换请求 ID 重复提出已满足的移动请求时，当前实验沿用原编辑器的事务行为，即便最终对象坐标相同也可能产生新版本号。此项与网络重发分开看待。
