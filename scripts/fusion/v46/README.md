# Brain V4.6 纯仿真双快速路径实验

本目录提供独立的 `sim_truth` 验证入口。正式 Brain 不导入这些模块。默认服务、原有数据库、前端、控制端、桥接层和 OLS 源码均保持不变。所有场景修改只存在于本次运行的临时副本，机器人仅生成预览。

本机实验批次为 [20261227-031319](../../../var/fusion-v46/20261227-031319/)，可直接查阅 [测试报告](../../../var/fusion-v46/20261227-031319/report.md)、[逐条 Excel](../../../var/fusion-v46/20261227-031319/results.xlsx) 和 [架构图](../../../var/fusion-v46/20261227-031319/architecture.svg)。

## 1. 复核或试用

### 本机前提

- 从 `robot_agent_brain` 根目录打开 Bash。`env.sh` 根据本机已有的 `robot_agent_integ` 环境和 V4.5 模型目录设置路径。使用 Python 3.12、中英文 Stanza 1.11.0 和 PyTorch 2.8.0 CPU。依存模型读取 `$STANZA45_HOME/models`，不在测试时下载。
- 本批次封存了三头权重、旧实验代码、任务、临时现场及哈希。复核时保留 `var/fusion-v45`、本地 OLS 资产目录和原 175 组历史归档。启动时核对封存输入，数据版本变化会停止试验。
- 测试端口为 `127.0.0.1:8160` 和 `127.0.0.1:8167`。原有服务未被复用。服务启动脚本不抢占已绑定端口，也不管理已有进程。27B 使用当前机器预装的 llama.cpp 及本地 Q4_K_M 权重，启动前检查空闲显存。无需打开浏览器、Gateway、OLS HTTP 或控制服务。
- 入口在独立 Python 进程内临时替换实验所需的调用点。不要在多租户进程或正式 API 工作进程中加载试验脚本。各阶段可以串行运行。同一会话的发布有互斥锁。

### 从封存结果复核，不需模型服务

在每个新终端先执行以下命令。

```bash
cd /home/cscvlab/lht/robot_agent_brain
export F="$PWD/var/fusion-v46/20261227-031319"
source scripts/fusion/v46/env.sh
```

核对封存文件、已生成场景及离线用例。

```bash
python -c 'from seal46 import check; check()'
(cd "$F/baselines" && sha256sum -c --quiet sha256)
(cd "$F/baselines/v45-later" && sha256sum -c --quiet ../later.sha256)
python -m pytest -q -p no:cacheprovider "$L"/test_*46.py
```

### 测新指令

在两个已初始化的终端分别启动实验服务。实验交付时这两个进程已停止。

```bash
bash "$L/serve.sh" embed
```

```bash
bash "$L/serve.sh" planner
```

在第三个终端使用同样的 `F` 和 `env.sh`，服务就绪后执行。每条带引号的参数代表一轮。多次运行会创建不同会话。

```bash
curl -fsS http://127.0.0.1:8160/health
curl -fsS http://127.0.0.1:8167/health
python "$L/live46.py" walkthrough46 '请给我加个苹果吧' '把它改成绿色' '删除绿色苹果'
python "$L/live46.py" walkthrough46 '增加一个杯子' '把杯子改成 #3366CC'
python "$L/live46.py" walkthrough46 --scene "$F/inputs/scenes/table.json" '放一件新的螺丝刀在桌子上'
```

`--scene` 需要完整的仿真 Scene JSON。省略时从空场景开始，首次新增自动初始化默认平台。`--new-task-at 2` 表示第二轮显式新开目标，仍受现场冲突与持物约束。普通演示没有离线相机输入。机器人特殊布局的同帧补测由 `preview46.py` 和 `offline_camera46.py` 单独提供。

每次演示会打印 `$F/playground/<随机编号>/` 下的实际目录，不会把结果写回输入文件。

| 文件 | 用途 |
|---|---|
| `summary.json` | 每轮路径、错误、生成调用、变更对象与版本 |
| `turn-01.json` 等 | 现场前后、三头打分、角色槽位、编译结果与服务回执 |
| `published/<会话>/current.json` | 对外可见的现场、下一实例编号及发布序号 |
| `published/<会话>/requests/<请求摘要>/receipt.json` | 原请求的最终回执，重复请求不重新编辑 |
| `private_attempt.json` | 失败前缀的私有记录，不能作为实际执行状态读取 |

示例用完后在两个启动窗口分别按 Ctrl+C。无需修改正式服务配置。若同一会话留有 `in_flight.json`，要先检查发布现场、任务台账和事务记录。不要直接删除标记重放。新建隔离演示使用新的会话目录。

## 2. 分工和授权边界

| 代码 | 职责 |
|---|---|
| `route46.py` | 沿用现有会话、租约、持物和现场资格检查。一个 0.6B 向量供领域、机器人、编辑三个头读取。只使用当前领域的操作头 |
| `runtime46.py` | 让 Stanza 与 JEV 并行。解析得到单个编辑或机器人候选，复用 V3.1 的真实会话台账和 V4 编译 |
| `slots46.py` | 用 Stanza 依存、已选操作的动词边界和双语词表拆分目标、颜色、空间修饰与参照。未消费的条件触发退出 |
| `edit46.py` | 对照 OLS 和场景实例，将唯一目标编译为 SceneEditPlan。先运行几何预览，再核对实际增删、颜色、邻居及位置 |
| `ols46.py` | 按资产引用核对改色能力。在绑定、补丁与对外发布处拒绝新写入的受限颜色，保留原来已有的外观 |
| `service46.py` | 真实 AgentService、SQLite、任务会话和 SceneEditor。只替换到本地 OLS 元数据和受限内存现场 |
| `atomic46.py` | 用一句话作为隔离发布边界。先暂存复合任务，失败则恢复本轮前的会话、现场与编号。故障中断时停止重放 |
| `guarded46.py` | 新增时已确认有多个候选且不存在唯一默认款，就把该歧义保留到完整编辑器入口。对已解析的改色目标检查 OLS 权限，即使新颜色与原值相同也要检查 |
| `catalog_answer46.py` | 将款式候选保留在待办的回执中。下一轮交 C+D 确认意图，核对原话、可选名称或编号、当前会话、场景与 OLS 版本 |
| `pending46.py` | 只用于已存在待办的双轮对照，比较原 C+D 提示和增加操作类型约束的提示。默认入口不使用该附加提示 |
| `check_color46.py` | 复现旧颜色重复写入，并对所有已绑定资产分别进行新颜色与原色的离线权限检查 |
| `walkthrough46.py` | 提供使用上述发布保护的本地命令行演示，不提供服务端入口 |

编辑只覆盖一次新增、删除或改色，新增允许一个参照物。按原规则核对删除授权、否定和数量。分类器不负责对象绑定，解析失败也不自动换动作。移动、旋转、缩放、图案与多轮修订交完整分支处理。普通“移到、挪到”按编辑，“放进、放到”按机器人，明确要求机械臂移动按机器人。

模型不会看到预期答案。Python 的字段提取需要通用双语词表与修饰范围校验。原有动作授权仍可能拒绝某些英文表达。机器人参数验证复用冻结的 V4.5 真值模块，现场模拟的空手状态只用于本实验。机器人绑定或预检无法确认时允许一次整段 C+D 回退。即使可编译也不调执行器。

## 3. 数据与证据

| 位置 | 说明 |
|---|---|
| `baselines/heads/truth.npz` | V4.5 单 Task 分类头 |
| `baselines/heads/domain.npz` | 原完整流程四分类头 |
| `classification/domain-paired.npz` | 新约定的领域头 |
| `classification/edit.npz` | 四类编辑头，含 standard |
| `freeze/manifest.json` | 模型、核心脚本和正式题目的 SHA256 |
| `inputs/*.jsonl`、`inputs/scenes/` | 含预期对象和操作的离线评分表、原始临时现场 |
| `primary/edits/records/`、`controls/A/records/`、`controls/B/records/`、`primary/oracle/records/` | 四条链路主测原始记录，`record.before` 与 `record.after` 为操作前后现场 |
| `publication/` | 整句提交保护和独立款式复测，与冻结首轮分开 |
| `publication/choices`、`publication/responses`、`publication/trialFinal` | 先只做保护，再绑定可选款式，最后独立核对名称和重启恢复 |
| `publication/dialogue`、`publication/dialogue2` | 同一批编号、否定、撤回与改口的初测及复核。两份都保留 |
| `playground/`、`audit/user_walkthrough.json` | 六段独立会话，包含用户答错编号、重新选择、取消与重复写入原颜色的结果 |
| `diagnostic/pending/` | 取原多轮对照中 15 组待办，在相同发布保护下独立诊断 |
| `examples/`、`independent/`、`adversarial/` | 计划原句、扩展资产和语气干扰 |
| `primary/history/`、`continuation/` | 354 轮原始现场预检、77 组从第一轮开始的实际续接 |
| `camera/` | 离线静态渲染相机帧、投影信息与机器人布局预览。只用于补测 |
| `technical/`、`issues/`、`audit/` | 技术事件、未通过原因、可复算明细 |
| `pre_ols/` | 收到严格改色要求前的调试快照，未计入任何正式成绩 |

`fit46.py`、`expand46.py`、`paired46.py` 分别构建基础头、编辑头和修订领域头。`develop46.py` 与 `guards46.py` 用于开发集。`seal46.py` 校验封存。`family_audit46.py` 检查句式重叠，`independent46.py` 测未用于主集的资产。不要在本批次目录重训或覆盖冻结输入。变更训练语料或权重时另开目录并重新封存。

## 4. 复算与补跑

从现有本地结果生成统计和 Markdown 报告，无需模型调用。该操作会重建当前批次的派生统计。

```bash
python "$L/aggregate46.py"
python "$L/report46.py"
```

Excel 构建脚本为 `results46.mjs`。使用本机已配置的 `@oai/artifact-tool` 和 Node.js，生成后检查导入、汇总公式及图片预览。可选择复制到本批次的构建目录中运行。

```bash
NODE="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
mkdir -p "$F/audit/book"
cp "$L/results46.mjs" "$F/audit/book/results46.mjs"
(
  cd "$F/audit/book"
  if [ ! -e node_modules ]; then ln -s "$NODE/node_modules" node_modules; fi
  "$NODE/bin/node" --max-old-space-size=8192 results46.mjs
)
```

主要复测工具如下。已有记录通过校验后会跳过，初始结果和技术重试分别保存。`live46.py` 在发现服务中断时停止并保留原始事件，待两个服务恢复后可接续。不要让多个进程并发写同一个实验目录。

```bash
python "$L/live46.py" bench46 edits oracle boundaries negative robot memory
python "$L/live46.py" baselines46
python "$L/live46.py" continuity46 baseline
python "$L/live46.py" examples46
python "$L/live46.py" check_transaction46 permissions scoped negative history
python "$L/live46.py" recheck46
python "$L/live46.py" prefix46
python "$L/live46.py" serial46
python "$L/live46.py" clarify46
python "$L/live46.py" clarify46 dialogue2
python "$L/live46.py" pending46 control
python "$L/live46.py" pending46 purpose
python "$L/live46.py" pending46 repeat
```

性能对照 `serial46.py` 需独占本轮测试服务。`history46.py` 和 `latency46.py` 分别负责历史预检和三轮语义计时。布局补测在实验 8167 的文本进程正常退出后改用 `bash "$L/serve.sh" vision`，再运行 `python "$L/live46.py" preview46`。这两种 8167 启动方式互斥。

## 5. 解释结果

在上面的环境中运行 `python "$L/quality46.py"` 可复核输出签名、主试验封存、前后场景和证据引用、Excel 公式与表格行数。结果另存为 `$F/audit/integrity.json`。

出现同名款式时，回复候选中能唯一确定的完整名称或带 # 的编号。选项仅在当前未完成的单目标新增中有效。没有明确匹配时不能创建物体。若完整流程不能确认取消，会保留待办并建议单独回复“取消”。已拒绝的改色和无效选款都不修改场景。选款答复失败时还会恢复相应的任务记忆，使用户可以重新选择。

- 各组编号独立。编辑矩阵与机器人原题都可能带 E 前缀，按工作表和证据路径区分。
- 原始 C 路径用 `Lab` 记录既有服务行为。事务和款式保护分别作为后续独立对照，命令行试用入口采用附带两种保护的 `GuardedLab`。复测没有覆盖首次错误。
- 结果分开统计分类、受理、场景实际变化、生成调用和耗时。转完整流程不等于任务成功。诊断、澄清和受阻按相应口径记录。
- 单目标快路正确并不能保证完整生成流程没有错误。逐条核对可先看 `issues/index.json`，再按记录里的路径查原始前后场景和回执。

