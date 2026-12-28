# Brain 服务可靠性 R1

R1 在 Web 入口管理接单、超时、异常回复和重启恢复。语义规划器决定用户要做什么。R1 根据已确认的执行证据判断下一轮能否继续。默认启用在独立工作区的 Web 服务中，原工作区和原服务保持原状。

## 请求方怎么接

1. 通过 `POST /sessions` 建立会话。沿用 `sessionID`、`browserID` 及固定的 `runtime_mode`。仍然只有一个活动编辑器绑定，同一会话一次只执行一个任务。
2. 每次用户输入分配不同的 `clientRequestID`，提交到 `POST /startTask`。响应丢失时重发原始请求，包括同一张照片或同一份 Scene。原浏览器、会话、请求键和指纹均匹配时返回原 `taskID`，即使用户已切换会话。这个只读操作不改变活动会话。换内容沿用旧键会得到 HTTP 409。
3. 用 `GET /queryTaskState?taskID=...` 读取 `terminal` 和 `state_detail`。等待时 `GET /queryTaskResult?taskID=...` 返回 HTTP 202。收到终态后用同一接口取 `reply`、`outcome`、`commitReceipts` 和 `recovery`。新任务优先按本轮输入语言回复。用户界面直接显示 `reply` 或提交错误的 `error.message`，排错时保留机器码和任务号。
4. HTTP 408 表示接收请求体超时。队列满返回 429。存储不可用返回 503。连接断开或是否接单不明确时，先按原键确认受理情况。只有用户主动发起的新一轮才换请求号。

| recovery.state | 下一步 |
|---|---|
| completed | 读取已确认结果。回放、日志或非必要副本失败不会让编辑再次入队 |
| planned_only | 只生成计划，检查 executed 和 dispatchable，不能推断已执行 |
| waiting_user | 依据澄清问题补充条件或发送独立任务 |
| retryable | 任务已保留。用户可以发“继续”“任务进度”“取消”，也支持 continue、status、cancel |
| reconciling | 有未确认的外部影响。暂停该会话的新写入，先核验原事务 |
| cancelled | 清除未完成目标，已提交的现场保持不变 |

查询、取消和恢复使用完整的独立话语。普通句子包含这些词时继续交给既有语义入口。`new_task=true` 表示显式新任务，不解除未确认执行或租约锁。重试时只沿用原目标，纯仿真核对当前场景摘要，视觉任务使用本轮新照片。不会把旧物体编号、先前手臂指令、场景文件或旧快捷预设重新提交。

## 状态边界

- SQLite 台账位于 `output_dir/agent_tasks.sqlite3`。HTTP 父进程持有排他锁，接单在一笔事务中检查幂等、会话占用和队列容量。工作进程必须持有该任务的有效认领标识才能推进阶段或写终态。入队后丢失内存通知会被定期扫描补回。
- 新服务只重新入队持久化为 queued 且没有外部影响的记录。已认领的任务中断后，优先取已保存的结果草稿。只有可信且未改变现场的普通自然语言目标才提供继续入口。发现旧版状态不明、租约未释放、写请求已发送或控制回执不明时，保留证据并暂停该会话。
- 写场景前先保存 transactionID，控制下发前先保存 request_id。丢失提交响应时通过 queryWorldCommit 查询原事务并核对现场。禁止重发 commitWorld 或控制命令。核验成功的回执先于日志、记忆补写和回放入库。返回成功后出现副本异常可查 metrics.publication_warning。命令文件、预览文件或会话检查点保存失败仍会阻止下发。
- `POST /resolveUncertain` 沿用现有 Gateway 核验协定。传 sessionID、browserID、原 transactionID 和 resolution，选择 resume 或 new_session。仅当浏览器绑定、原任务、事务、回执、版本和现场摘要等证据吻合才恢复。中断的普通单步编辑可以依据已提交的原回执恢复检查点。多步或控制结果不明确时保留锁。new_session 的核验成功后原会话保留历史且禁止重新激活。禁止手动改数据库清锁。
- 使用 ManifestState 的 `context_mode=v3.1` 持续保留当前目标、待办和已确认条件。最近失败轮次窗口与目标寿命分开，默认保留五条近期记录并累计归档数。超过五轮可以继续补充。技术故障不消耗用户补充次数。视觉模式按最近八个实际目标和澄清问题取上下文。进度查询不占名额，取消和新任务隔离之前的目标。旧版 v2 保留原兼容策略。切换到 v3.1 还要求 compact_v1、结构化输出及已配置的路由地址。
- 模型重试只针对可恢复的技术错误，同一请求的同一阶段至多额外一次。已有语义修正、超长任务续拆与重试分别计数。JEV 暂时不可用时，允许本机已配置的主模型按原四分类协议分流。路由不确定、动作未获授权或对象未确认时不会获得额外权限。仿真视觉和真机仍按各自的视觉入口生成预览。
- 生产入口使用 spawn 工作进程。工作进程超时或退出时，父进程回收它并继续处理其他任务。注入自定义平台、模型或持物反馈的测试实例只使用一个进程内协作执行器，不能强制中断任意 Python 线程。只有正式服务分支有进程级终止能力。不会自动重启操作系统或已退出的 HTTP 主进程，主进程由现有服务管理器或人工拉起。

## 配置和监控

现有配置文件可省略 reliability。下列默认时长单位均为秒。任务总时限与步骤数量独立。

```json
{
  "reliability": {
    "workers": 2,
    "queue_limit": 32,
    "request_timeout": 30,
    "queue_timeout": 120,
    "startup_timeout": 60,
    "stall_timeout": 120,
    "task_timeout": 7200,
    "router_timeout": 3,
    "parse_timeout": 3,
    "model_timeout": 45,
    "complex_timeout": 90,
    "reconciliation_timeout": 25,
    "playback_timeout": 15,
    "shutdown_grace": 15,
    "progress_interval": 4,
    "router_fallback": true
  }
}
```

普通和复杂模型调用同时受既有提供方超时约束。控制阶段使用既有执行超时另加 30 秒，仍受任务总时限约束。模型容量不足时可将 workers 调到 1，避免大请求争用同一推理实例。具体值先结合线上请求长度、模型上下文预算与最大控制时长评估。

`GET /health` 中的 supervision 包含 workers、isolation、active_ids、queued、supervisor_failures 和 storage。任务恢复见 recovery，重试和分流见 metrics.reliability。内部错误记录位于 `output_dir/_diagnostics/<taskID>/`，接单前的错误使用 0。记录异常类型、阶段和栈位置。原始模型证据及数据库可能含用户指令或图片，只供本机诊断，避免公开整个工作目录。

## 隔离验证

在 R1 仓库根目录使用已有 Brain 的 Python 环境。下面的测试均无需真实控制。每次设置新的 RR，避免覆盖此前记录。

```bash
export PYTHONPATH="$PWD/src:$PWD/brain_tests"
export RR="$PWD/var/reliability-r1/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$RR/tests" "$RR/logs"
python -m pytest -q -W error brain_tests/test_reliability_r1_*.py --junitxml="$RR/tests/release_360.xml"
python -m pytest -q -W error brain_tests/test_r1_*.py --junitxml="$RR/tests/release_extra.xml"
python scripts/reliability_r1/http_burst.py
python scripts/reliability_r1/session_probe.py
```

http_burst.py 通过真实 `python -m robot_agent_brain serve` 启动两次临时服务，使用系统分配的回环端口、独立配置和数据库。模型、设备和照片均由测试提供。session_probe.py 在同一会话中反复查询进度、取消、注入故障并恢复，默认四次启动。两个脚本结束后关闭自己启动的进程。正式启动前请检查环境变量中的 ROBOT_BRAIN_* 覆盖项，尤其是 output_dir、控制开关、模型端口及工作目录。不要使用正在运行的实例的数据目录。

如要重放两个语义分支的冻结证据，另开一个 shell，先为隔离的 Qwen3-0.6B 向量服务准备 18660 端口。完整实测还要单独准备 18667 端口的 27B。脚本不自动启动模型，连接限制在专用回环端口。R1_SOURCE 只能指向另一个只读来源工作区，包含实验归档和测试画面。

```bash
export R1_SOURCE=/home/cscvlab/lht/robot_agent_brain
export R1_RUN="r1-$(date +%Y%m%d-%H%M%S)"
export RR="$PWD/var/reliability-r1/${R1_RUN#r1-}"
mkdir -p "$RR/logs" "$RR/tests"
source scripts/reliability_r1/fixtures.sh
python scripts/reliability_r1/integrated.py check
python scripts/reliability_r1/paired.py
PYTHONPATH="$BASE/scripts/fusion/v49:$PYTHONPATH" python scripts/reliability_r1/http48.py --fast-only --policy 49
source scripts/reliability_r1/compat49.sh
python scripts/reliability_r1/paired49.py
R1_WIRE=1 R1_PAIR_TAG=checked python scripts/reliability_r1/paired49.py
PYTHONPATH="$BASE/scripts/fusion/v49:$PYTHONPATH" python scripts/reliability_r1/integrated.py quick49
```

如果需要新的模型推理，在加载 compat49.sh 之前运行 `python scripts/reliability_r1/http_smoke.py` 做三模式检查，在加载之后运行 `python scripts/reliability_r1/live49.py` 做 200 组 HTTP 回归。对仍未解决的 V038，保持同一运行目录，单独运行 `python scripts/reliability_r1/recovery_probe.py` 复播前三轮，再分别补充完整指令和取消后新任务。该脚本只对这组原始三轮记录继续测试，不调整原始评分。生成模型只用于识别、路由和规划。仿真 Gateway 使用存档场景的本地副本。真实硬件不会接收任何调用。离线回放严格按调用顺序与完整请求哈希复用已有输出，不把复用的响应计入新推理。脚本会校验已有结果，源文件或输入改变后请使用新的 R1_RUN。

**集成范围**　V4.8 和 V4.9 的实验策略在隔离 Python 进程中按会话挂载，使用独立结果暂存和最终发布。不要在多个并发会话中全局启用脚本级临时替换。R1 Web 本身不自动启用这些实验策略。生产发布还需要把定版语义入口接为线程或进程隔离的正式适配器，选定模型资源并完成部署环境核验。

## 交付核验

`scripts/reliability_r1/package.py` 用本次隔离目录的初始文件清单和增量备份生成源码快照及可逆补丁。在临时目录验证按顺序应用、按反序撤销以及逐文件摘要。对独立来源仓库仅执行 `git apply --check`。该工具需要初始清单和只读来源路径，不能用于替代常规 Git 备份。

`scripts/reliability_r1/report.py` 核对本次命名的实验批次和 XML，生成汇总和逐轮 CSV。`--check` 只核验已经完成的批次。其他运行日期或缩小后的测试集无需使用本次发布专用的报表工具。

## 回退

- 本轮没有替换原服务。停止 R1 测试实例后可直接使用原入口。保留 R1 的数据库、日志、任务目录和回执，不能把实验数据库交给旧版服务。
- 若手动合入了 R1 补丁，先停止该实例、确认没有进行中的外部效果，并备份代码和独立数据。核对 `git apply --reverse --check <补丁路径>` 后再对同一版本执行反向应用。反向补丁只撤回 R1 代码，不应撤回另一工作区的快路成果。
- 要还原开始前的源码快照，在空目录解开 baseline/workspace-before.tar.gz，再核对 baseline/files.sha256。压缩包覆盖清单中的已跟踪及未提交文件。不要在另一对话工作的目录内直接解压。
