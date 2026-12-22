# 仿真 Brain 融合版 V2 使用说明

这是独立端口试用版。保留原系统 8099 / 8500 的进程、数据库和浏览器窗口。测试系统使用 8098 / 8501 并新建会话，复用本机 8080 的大模型和 8000 的 OLS。模拟控制仍然使用既有桥接和控制程序。无真机下发入口。

## 一次任务会经过哪些步骤

| 阶段 | 原路径 | 融合版 |
|---|---|---|
| 上下文 | 失败链、对话焦点和步骤记录 | 结合这些记录，为同一会话维护目标、修订、剩余任务、预测与已确认现场 |
| D | 拆分并给出类别 | 只拆原句，校验原文覆盖与进度。必须收齐所有页，才能继续 |
| 决策 | 取 D 的分类 | 所有原文子句一次交给本地分类器。检查缺项、错位和读写冲突。锁定路由后 U 不能自行改道 |
| U | 共享理解入口 | 四个专用提示词与可达 Schema。重试也限制在本域。方位、单位、颜色、数量和中英文约定共用 |
| 执行 | Gateway、编辑器、控制任务 | 沿用现有仿真契约。合并相邻操作，按已确认的回执依次推进，保留逐段证据 |

U-Edit 读取当前对象和可用资产。U-Layout 读取支撑面、成员及几何。U-Query 读取查询所需的现场。U-Robot 的用户输入仅有当前指令和语言任务记忆，Schema 也只由协议及语句约束产生。平台、姿态、OLS 目录、位置、截图与现场对象列表不进入机器人理解。之后由 `semantics/robot_language_binding.py` 及既有绑定、分臂、技能规划代码读取当前现场。单臂与双臂均由原仿真链路下发。模型路由冲突时停下，不将编辑或查询指令转换为抓放。

服务端在 `models/qwen_http.py` 的融合路径启用拆分和批量决策。`models/prompt_templates/fusion_*.txt` 是提示词，`models/fusion_domains.py` 生成各分支约束。原版不设置 `ROBOT_BRAIN_FUSION_ROUTER_URL`，保留原先 D 和 U 协议。切换模型需重启**隔离 Brain**，不要在一次测量中途切换。

## 会话状态

在可继续的歧义中，恢复模型读取未完成目标、已经确认的条件和当前输入。历史在前，当前话语放在最后。用户这轮已经给出新的目标和动作时，采用本轮原句，哪怕要引用另一个物体。换动作和消除歧义是两个决定。尚未选定任何成员时，无法仅凭“另一个”指定实例。完成的步骤不可借恢复自动重放。

普通续接由该模型判断是否另起任务，不在前面再跑一遍独立指令分类。例外包括明确取消、命中已有封闭选择的短答、用户主动点选新任务。旧链已达到上限或发生已确认副作用时不能恢复。在这种情况下，仍允许明确的新指令从头规划。若模型建议把未下发的旧动作一起追加，还要单独核对用户是否授权包含这些动作。

以“增加一根香蕉，再把苹果放进篮子”为例。如果两个苹果需要用户选择，第一步的事务已经提交，第二步仍在等待。下一轮说“左边的”时，恢复器只补上抓放的选择。若这时关闭了仿真执行，目标进入 `planned`，预测可以显示搬运结果，查询仍读取当前 Scene。用户另说“换成托盘”时，保留已选的苹果。已确认放进篮子后再说同样的话，就需要基于当前现场做新的搬运。

| 数据 | 保存位置 | 更新依据 |
|---|---|---|
| 原始目标、当前目标、修订、等待处理的动作 | `goals.original_goal/current_goal/revisions/remaining` | 用户输入、澄清和真实步骤台账 |
| 预测 | `goals.predictions` | 计划请求、Commands 和技能声明的预期效果 |
| 已确认现场 | `goals.confirmed` | 成功提交的版本和摘要、关注的对象、持物、回执和控制运行编号 |

同一轮重复送达沿用请求记录。实时投影保留最近 32 次修订，逐轮原始记录留在磁盘。运行期不把整份历史重新塞进模型。失败恢复只能看到待完成目标的语言信息。

- 运行中继续返回 `task_busy`。待核验的事务、租约或控制反馈优先处理，普通修订和新任务不能越过未决状态。
- 局部补充继承已确认的选择与目的地。修改只替换相关条件，追加从未完成的内容继续。明确的独立新任务会结束旧失败链。取消清理剩余目标，之前确认的修改保留。
- 若上一步已完整解析，只因无法唯一绑定一个对象而反问，台账会保存待选角色和这一子句。只回答一种颜色或一个比较方位时，可以在该角色上直接补条件。取得租约后再次对照场景摘要和资产版本，仍需通过实际绑定和后续规划。没有匹配、结果平局或现场已有变化时，不能沿用旧的对象选择。
- 更复杂的回答由恢复模型理解。仍须重读整句时，核对已确认的筛选条件会比较语义值和对象角色。例如“蓝色那一支”和蓝色筛选条件可以相符，目的地的蓝色不能证明源物是蓝色。查询当前可见属性是独立目标，询问计划执行到哪一步则由记忆回答。
- 逐步提交。出现澄清时保留已经确认的编辑，恢复使用步骤台账。未执行的计划使用 `plan_ready`，此时后续依赖步骤等待，查询不能把预测位置当作现场。
- 若理解或语义校验失败，且尚未下发、没有副作用、当前场景与失败前完全一致，用户可以明确要求“继续刚才没完成的步骤”。恢复器从台账读取原子句，重新走拆分、锁定路由、理解和绑定。该次恢复记录为 `source=step_ledger`。若失败原因是对象不唯一，仍需用户补充条件。已发生部分控制动作时禁止重放整段。
- 已确认持物只有在控制提供可恢复的检查点且身份、版本、抓持对象和装配一致时才可延续。无关编辑确认后可沿用未改变的抓持证据。缺少证据时不能伪造一次抓取或释放。
- 记忆属于仿真会话。按真机系统的生命周期思路移植，运行时不依赖真机代码、照片或数据库。
- 排查从 `runtime/tasks/<sessionID>/conversation/turns/web-<taskID>.json` 开始。查看 `turn.step_ledger` 的来源子句、执行状态、请求 ID 和事务。实际模型记录在 `diagnostics/`。建议通过审计 CSV 定位对应文件，避免把同一用户轮的不同模型调用混在一起。

### 哪些步骤可以复用

正在等待澄清时，恢复模型可以选择追加目标。它只能从本轮消息引用完整原句或引导分句后完整的剩余原文。原来等待的步骤和已有选择不会改变。补充明确后，已保存的角色可以直接补全，只有尚未拆分的新内容进入拆分器。用户消息边界与未运行的既有段落都保留。同一原句内的连续操作仍会合并，包括跨拆分批次的操作。

同一个会话每次只处理一项当前目标。取消、已解决或已被替代的澄清保留在历史记录里，不会接管新任务的回答。达到次数上限或需要核验的任务仍受原有保护。重启后以逐步执行台账为准。只有缺少台账的单步请求才从结果恢复必要字段。

- 发生实例歧义时，保存通过语义校验的单个步骤、未绑定角色、Scene 摘要和 OLS 修订号。若补充句和 R 的修改记录都明确指定同一个比较级方位或筛选颜色，可以在该步骤上更新对应角色。动作、数量、放置关系和其他角色继续沿用原值。步骤随后重新绑定对象，走原有执行与回执流程。
- 已解析的一步不必再次经过 D、分类器和 U。查看结果中的 `metrics.semantic_reuse` 和 `metrics.model_stage_counts`，区分字段修订和重新理解。场景或目录变化、跨多个动作、已收到执行或提交回执、仍有队列待处理时不走这条路径。
- 组合任务中的查询保留该步当时的答案。后续步骤改变现场也不会改写之前的回答。单个步骤的模型证据保存在磁盘，Web 服务只在处理这一条用户消息的过程中持有临时记录。任务结束后清理模型响应和路由缓存，会话目标与已确认状态仍然保存。

### 模型输出和物体证据

融合版用发送给模型的同一份专用 Schema 校验响应一次，再按固定映射还原字段、检查任务语义及资产。每个请求单独构造动态约束，只有静态字段映射和基础结构共享。独立回放的紧凑文件仍按通用完整协议校验。

#### 语义只解释一次

每个 U 请求用 `ClauseLiterals` 保存原句可以引用的数值、颜色、距离和显式执行臂。生成约束、核对结果和技术重试共用这份证据，随请求释放。候选池和处理数量的角色由模型选择。编辑与查询的颜色证据按同一份现场名称表核对，包括目录标签、别名和用户自定义名称。机器人理解只使用任务语言和任务记忆。

发现数量、角色或颜色前后矛盾时，保留原始回答和错误信息。允许重试的情形要求模型提供完整的新回答，系统不会把验证器猜到的数量替换回任务。

同一个编辑步骤使用内嵌的目标、参照物和动作参数。操作列表的 `uniqueItems` 要求每项都不同。模型把一个动作原样写出两遍时，Brain 在分配内部编号之前就能发现，保留这份原始回答并允许一次修正。两份相同的缩放不能在一次提交里叠乘。第二次仍重复时本步停止，不能删掉一项后擅自提交。两个不同目标、不同落点和用户在后续步骤明确要求的重复操作相互独立。

未执行的计划中，修改动作和修改某个角色的条件需要区分。续接模型先给出原文动作依据及本轮目标。若本轮只需拿在手里，`grasp_only` 分支只能表达一个带筛选条件的源物，不能填写去向。执行前检查后续任务是否仍为拿取，避免重新带入已撤销的放置动作。若仅修改筛选条件，之前有效的动作可由当前提案提供，已撤销的旧版本只能通过显式恢复重新启用。

机器人 U 在用户历史之后读取当前子句。比如取“另一个”时，模型可在源物或目的物上分别选择 `except_focus`。这个值只表示扣除上轮已确认的实例，不携带方位。若上轮仅询问了要选哪一件、没有可靠的焦点，不能据此猜出左右。

新会话的紧凑编辑、查询和操作使用 `u.roles.v15`，布局使用 `u.layout.v4`。磁盘保留原始回答、请求 Schema 和展开结果。历史请求可按原 Schema 解码，包括布局 v2、v3。公开的 ArrangementSpec、控制端 Commands 和未启用融合版的服务保持兼容。

同一句话中，紧接已确认步骤的编辑和查询可以从该步骤的 `step_result` 引用中选择省略的主语。这个入口只授予上一步确实产生的当前焦点。新的用户消息、不同追加任务以及原始场景派生不会自动获得这个权限。显式指代仍走已有的会话级权限。

操作理解用 `{"held":"物体名"}` 表达执行前已经握在手里的目标。如果用户没有指定名称，允许使用 `held_item`。绑定时取物品描述与已确认持物的交集。空手、名称不符、持物状态未知或两手都符合且未指定手臂时都不会随机挑选。单独生成计划不会改变真实持物记录。

| 决定 | Qwen 给出 | Brain 负责 |
| --- | --- | --- |
| 数量与范围 | 在每个参与对象上填写 `ct`。正整数表示指定数量，`all` 表示全部，`pool` 表示供挑选的候选数 | 区分实际处理数量和候选总数，核对当前实例。不得把一句话中最先出现的数字套给其他对象 |
| 新增与替换 | 在新物体角色中选一次 `ak`，从本次目录选出“规范名@资产键” | 验证目录、可用性，按选择建立实例。名称相同的多个款式保留不同键 |
| 现有对象 | 根据名词在动作中的角色选择 `n`。同类多款可引用一个 `name_sets` 键 | 通过同一份 OLS 词表查询该键覆盖的候选，按实际角色的数量和条件选实例。查询和编辑无需再让模型回填独立的类别与别名 |
| 选择与落点 | 原对象的空间筛选放在 `by`，操作终点放在 `pl`，无筛选用 `any`。同句早先的编辑结果可用 `use` 加序号引用 | 校验引用已产生且仍有效。桌面区域属于支撑关系，物体间偏移属于方向关系。模型不再同时填写两套终点或自编操作 ID |
| 颜色 | 已有物体的 `cl` 是原色，新增物体的 `cl` 是初始颜色，改色目标写入动作的 `p.color` | 读取实例覆盖色、核对证据、写回已选中的实例。缺失必要证据时保留错误或有限重试 |
| 共同移动 | 用当前可用的 `fh` 引用已确认的一个物体或一个完整对象组。可在更早的对象组和最近一次选择之间区分 | 逐个检查句柄所属请求、成员与现场。整组动作可以跨资产种类。保留用户显式选择的范围 |
| 其他成员 | 用 `base` 区分剩余成员与包含上一轮选择的集合，本句明确排除的条件归属对应角色 | 对已确认的实例编号做集合差，不向模型授予任意编号读写权 |
| 距离 | 给出原文的数值和单位短语，区分动作行程和目标间距 | 单位换算和长度证据检查。一次共同移动使用一个行程，不再让模型再填一次换算后的米数 |

举例来说，“向前移动它们 5 厘米”的编辑参数只需一个移动动作、一个本次下发的对象组句柄、方向和距离。编辑器凭当前会话保存的组成员进行逐件位置核对。用户随后新建会话、删除成员或导入其他场景，旧的句柄不能再授权本次操作。

传给编辑模型的是本次请求中的相对引用。假设上一轮涉及两只苹果和一根香蕉，`r1.all` 代表这三个对象，`r1.of.apple` 代表组内两只苹果，`r1.of.banana` 代表组内那根香蕉。模型可以给移动对象和落点参照分别选角色。参照必须是一个实例。模型看不到用于授权的散列，保存到会话的仍是原始身份。若用户提到目录以外的名称，模型可在对应角色用 `unlisted` 引用原文。该分支只产生澄清，不获得对近似名称或原编号的访问权。

将整组移动到桌面区域时，先查找整组旋转后水平外框能放入的合法位置，保留相对偏移。原来分布过宽时，再在临时场景内为成员分别搜索，将已经落位的成员计入占用。最终核对每个成员的区域、工作区、支撑和碰撞。原地一起平移仍按同一位移处理。

布局的数量归属与已有物体分开处理。

- 新增时由模型标明数量来源。给定数量为 `given`，用户授权自定为 `delegated`，明确范围为 `range`，下限为 `at_least`，给齐行列数为 `grid`，缺少必要数量为 `missing`。单种资产只给总数，多种资产分别计数时由各项相加。原句中的数字提供可引用值，模型决定各自修饰哪个角色。
- 只指定行数和列数的规则网格，用 `grid` 提供两维，规划器用行列乘积取得格数。另有独立的总数时必须同时满足。模型用 `row` 或 `column` 声明排布方向，展开为桌面 x 轴或 y 轴，按原位置挑选成员的条件单独保存。
- 重排同名的三个对象时用 `existing` 声明一个条件和一个件数。成员列表与布局槽位都从这一份声明生成。已登记的排列可按 `registered` 引用原槽位。
- 重排时从 `inventory` 选择一组已有对象。例如 `previous:all` 表示上次的整个对象组，`previous:asset:apple` 表示这组中的苹果，`table:asset:apple` 表示桌面上的苹果，`scene:class:fruit` 表示整个场景中属于水果类别的物体。集合根据现场生成，只有确实能区分的子集才单独列出。程序从本次快照取回编号，核对类型、作用域、数量与支撑。模型手填的编号仍需本轮用户授权。兼容读取旧的 `previous_group`。
- 对象表用 `in_previous_selection` 标出上次确认的成员，不必从数量反推成员身份。布局的 `surface_region` 明确区分任意位置 `yd=any` 与指定中心 `yd=center`。对允许自由放置的自动间距规则图形，先在指定支撑面内求整组避障所需的最小平移，保留相对位置。平移候选仍须完整通过支撑、边界、间距和碰撞检查。已有碰撞证据时，如果继续增大间距导致越界，报告最后的冲突对象并记录停止原因。
- 使用上述协议时，旧版的布局动作猜测、方位正则和整句数量推断均不参与运行。旧版兼容逻辑只用于原有入口和全量协议。
- “摆一个图案”的图案数量不授予改变成员数量的权限。缺少数量、已有成员和自主选择授权时请求补充，不能用默认值 1 直接提交。

融合版仍保留四项独立保护。执行方向冲突时停止，不能用编辑或查询启动机器人。模糊引用不能变成任意实例。实际修改以合法的几何与 Gateway 回执为准。没有有效控制反馈时，记忆中的预期位置不能用于回答现场问题。

已由资产目录和场景匹配到具体模型后，英文复合名称最后的名词有时会重复出现在标签中。它不再被当作材质等附加条件。不能只凭名称末尾相同去替代另一种资产。颜色、材质、款式、编号和数量等条件分别核对。

#### 词表与权限边界

- `semantics/noun_index.py` 建立当前名称、类别、完整别名和标签的集合。一个英文词如果同时是资产名和一组物体的通称，只有中英文元数据共同指向同一完整集合时才允许表示整组。用户指定更具体的名称时，完整名称优先。新建对象仍按资产键解析。
- `models/fusion_roles.py` 负责约束可选字段，编辑与查询共用支撑物参照权限。默认工作台可作为新增落点，不能在缺少依据时强行用作筛选原对象的条件。操作分支不会在理解之前接收这份现场词表。
- 原文含有可识别的颜色时，取各颜色的原词、标准名称和精确色值形成候选集。角色分配交给模型。现场物体恰好带有另一颜色，不授权模型将它加入本轮筛选。带透明度的十六进制值保留全部位数。
- 焦点词只授权读取当前会话中可用的引用。同一历史对象可作为动作目标或落点参照。模型输出指定角色，Python 根据授权表查编号。明确的排除短语不能同时授予排除上轮对象的权限。
- 已有目标的方位由实际姿态下的几何计算判定。自动新增指定方向受阻时，先试相邻物体包围盒外最近的合法侧向偏移，再试规则候选。所有候选执行相同的支撑、边界、净距和碰撞检查。指明距离或紧贴时保持用户指定的约束。

### 长指令与现场一致性

一条包含多步的消息只占用一个执行任务。编辑与查询按顺序读取前一步已确认的现场。连续的机器人子句组成一个控制段。分解回执保留各子句原文，组段时保留原句已有的连接词。用户问当前场景的数量时重新查询，询问上个计划是否完成时核对执行状态。

启用融合路由并使用 Linux 本机 OLS 时，第一次校验带版本的几何缓存仍读取全部资产并计算 SHA256。后续子步骤重新检查文件清单、设备号、inode、模式、长度、修改时间和 inode 变更时间。只有这些信息都相同，才在同一个任务内复用之前的哈希。每次仍核对缓存声明的哈希、资源版本、模型身份和几何。清单变化触发全量校验，任务中途切换资产版本会停止后续步骤。下一条消息重新开始校验。独立健康检查、原版入口和非 Linux 环境保留逐次校验。

## 启动

使用已装好项目依赖的 `robot_agent_integ` 环境。在每个新终端切到仿真 Brain 根目录，设置同一个绝对路径。首次运行创建新目录，重启恢复时复用原测试目录。

```bash
cd /home/cscvlab/lht/robot_agent_brain
conda activate robot_agent_integ
export FUSION_RUN="$PWD/var/fusion-v2/my-isolated-run"
export PYTHONPATH="$PWD/src"
umask 077
mkdir -p "$FUSION_RUN"/{runtime,logs,inputs}
```

模型文件置于 `$HOME/models/fusion-router/`。文件名为 `Qwen3-0.6B-Q8_0.gguf`、`Qwen3-1.7B-Q8_0.gguf`。原始文件参见 [Qwen3-0.6B](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF) 和 [Qwen3-1.7B](https://huggingface.co/Qwen/Qwen3-1.7B-GGUF)。可用 `FUSION_MODEL_DIR`、`LLAMA_SERVER` 覆盖模型路径和 llama-server 路径。启动脚本核对完整 SHA256，在 CPU 上运行，关闭思考和上下文位移。两模型比较时分别启动两个终端，普通试用只启动选定的一款。

| 进程 | 在独立终端前台执行 |
|---|---|
| 0.6B，8100 | `bash scripts/fusion/start_router.sh 0.6` |
| 1.7B，8101 | `bash scripts/fusion/start_router.sh 1.7` |
| Gateway，8098 | `python scripts/fusion/isolated_gateway.py --web-root ../web-frontend-master --run "$FUSION_RUN/runtime"` |
| Brain，8501，仅规划 | `bash scripts/fusion/start_brain.sh` |
| Brain，8501，仿真控制 | `FUSION_EXECUTION_ENABLED=true bash scripts/fusion/start_brain.sh` |

两种 Brain 模式选一种。隔离脚本未指定参数时使用 1.7B 对话分类，仅做规划。新实验使用下文的 0.6B 向量分类。脚本沿用当前本机 WebEditor 的认证配置和 Brain 的仿真执行配置。凭据只在本机配置。打开 [测试页](http://127.0.0.1:8098/)，登录并保持一个活动测试页。确认 [测试 Brain 健康](http://127.0.0.1:8501/health) 中浏览器已绑定、资产一致。不要让手工测试与同一 Gateway 的批测争用页面。

健康响应中的 `decision_router.model` 与 `decision_router.status` 指示所选决策模型。启动小模型前可按 `lscpu -e=CPU,CORE` 为 `FUSION_ROUTER_CPUSET` 指定不同物理核心上的 Linux CPU 编号。两模型请使用相同设置，分开测量。

### 直接从原句分类

对话对照组使用 `/chat/completions` 和候选动词提示。向量版本使用本机 GGUF 最后一层的句向量和独立的四分类器。一个批次只有一次 HTTP 请求，每个子句单独编码，模型输入没有候选类别提示、场景及会话数据。分类器的拟合用明确列出的 8 份开发语料，合计 3,000 条。评测集和现场照片不参与训练。只拟合分类器，不更新 Qwen 权重。

准备本机 Python 环境中的可选依赖 `python -m pip install -e '.[router]'`。在模型终端运行 `bash scripts/fusion/start_router.sh 0.6 readout`。同一个端口只能启用一种后端。在另一个已设置上述变量的终端运行以下命令。

```bash
export FUSION_ROUTER=Qwen3-0.6B
export FUSION_ROUTER_WEIGHTS="$FUSION_RUN/router/fitted/06.npz"
if [ ! -f "$FUSION_ROUTER_WEIGHTS" ]; then
  python scripts/fusion/fit_router.py 0.6 "$FUSION_ROUTER_WEIGHTS"
fi
bash scripts/fusion/start_brain.sh
```

使用 1.7B 时，相应换成 `1.7 readout`、`Qwen3-1.7B`、`17.npz` 和 `fit_router.py 1.7`。切回对话分类时，先停止隔离 Brain 和对应的小模型，运行 `unset FUSION_ROUTER_WEIGHTS`，再按上表启动。`/health` 显示配置模式、模型登记状态和所加载文件的 SHA256。模型登记不保证端点协议正确。用下面的只读测试核对真实批量请求。

```bash
python scripts/fusion/sequence_validation.py "$FUSION_RUN/seq-readout" --router 0.6 --weights "$FUSION_ROUTER_WEIGHTS"
```

每条记录保存四种得分、顺序索引和耗时。得分不代表概率。数值平局时停止，机器人类别还保留额外的低分差保护。模型缺失、向量维数不符、重复序号、非法数值和模型不匹配会阻止下发。读写冲突和机器人动作的授权在决策之后独立核对，程序不会修改分类结果来迁就执行。重新拟合或切换提示词时使用新目录。

长批次前可固定 Brain 源码、Schema 和提示词，避免开发期间修改文本影响运行中的请求。启动测试 Brain 前运行以下命令。保留项目内的原配置位置以便正确解析 OLS 路径。启动时核验配置与留档相符。

```bash
export FUSION_VERSION_DIR="$FUSION_RUN/versions/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$FUSION_VERSION_DIR/frozen"
cp -a src config "$FUSION_VERSION_DIR/frozen/"
(cd "$FUSION_VERSION_DIR/frozen" && find src config -type f ! -name '*.pyc' -print0 | sort -z | xargs -0 sha256sum > validation.txt)
bash scripts/fusion/start_brain.sh
```

恢复读取工作目录时先停止隔离 Brain，执行 `unset FUSION_VERSION_DIR` 后再启动。固定版本只覆盖 Brain，技能规范、模型、OLS 与其他服务另行记录。

| 测试目录内的路径 | 内容 |
|---|---|
| `runtime/catalog/joints.json`、`runtime/catalog/geometry.json` | 按项目清单从本地 OLS 只读生成的关节、几何缓存。升级 OLS 后核对清单，使用新目录启动 |
| `runtime/tasks/agent_tasks.sqlite3` | 8501 的任务、请求幂等记录 |
| `runtime/tasks/<sessionID>` | 独立现场、修订日志、逐步结果 |
| `runtime/gateway` | 8098 的状态、事件和轨迹缓存 |
| `runtime/dispatch/<request_id>` | 独立控制请求、输入和实际输出 |
| `diagnostics` | D、决策、U、失败恢复和技能等模型请求、响应、计时和重试 |
| `audit` | 截图与场景身份、回执、记忆和控制证据核对 |

## 批量复测

原工作表 `测试矩阵` 的前三列依次为 `测试大类`、`功能小类`、`用户指令`。每一行新建一个会话，单元格内换行才会开启下一轮。逗号、句号及“然后”留给 D 处理。增加两列时使用精确的表头。

- D 列 `预设场景` 放置一个本机 Scene JSON 的路径，相对路径从 Excel 所在目录解析。留空沿用原测试的空场景。移动预设工作簿时连同 `presets/` 一起复制。
- E 列 `逐轮预期` 按行对应各轮。简单格式为 `answered|scene_query|数量及成员正确`。多类用加号连接，例如 `simulation_completed|scene_edit+robot_task|先改色再抓放`。也接受单行 JSON。可用结果为 `scene_updated`、`answered`、`clarification_required`、`plan_ready`、`safe_rejection`、`capability_unsupported`、`simulation_completed`。
- 预期中的文字用于人工复查。自动检查依据状态、顺序、回执、Scene 差异和显式断言。特别是先提交一次编辑再澄清，可以写 `{"outcome":"clarification_required","assertions":{"committed_prefix":["scene_edit"]}}`。检查必须有完整的逐步 digest 与提交回执，澄清本身不许写回。默认澄清仍要求整轮不变。

```bash
# 指向实际工作簿。一次只运行一份，以免同时占用浏览器。
cases="$FUSION_RUN/inputs/final/预设场景55组.xlsx"
python -m robot_agent_brain batch --cases "$cases" --transport service \
  --agent-url http://127.0.0.1:8501 --gateway-url http://127.0.0.1:8098 \
  --task-timeout 1200 --output-dir "$FUSION_RUN/live55"
```

预设工作簿按仿真控制模式验收。仅看规划时用对应的 `plan_ready` 预期。模拟动作失败可留下轨迹，不能据此计为成功。前置状态未实现的后续用例单列阻塞；另起独立预设核对规划时，结果分栏记录。

```bash
# 从本地 OLS 快照导出 11 个预设、装配清单和用例文本。输出到空的新目录。
python scripts/fusion/prepare_presets.py ../ObjectLibraryServer/data "$FUSION_RUN/inputs"
python scripts/fusion/interaction_cases.py "$FUSION_RUN/inputs/dialogue.json"
# 以下示例读取一次已有 live55 运行。
python scripts/fusion/evidence.py "$FUSION_RUN" live55
python scripts/fusion/check_memory.py "$FUSION_RUN" live55
python scripts/fusion/inspect_domains.py "$FUSION_RUN" --label live --suites live55
# 安装了原有前端依赖时可直接复用其轨迹解码器，产物只写到测试目录。
mkdir -p "$FUSION_RUN/tools"
../web-frontend-master/node_modules/.bin/esbuild ../web-frontend-master/editor/src/traj.ts \
  --bundle --format=cjs --platform=node --outfile="$FUSION_RUN/tools/web-decoder.cjs"
python scripts/fusion/check_playback.py "$FUSION_RUN" live55
```

### 验证口径

```bash
ROBOT_BRAIN_OLS_DATA_ROOT="$(realpath ../ObjectLibraryServer/data)" \
ROBOT_BRAIN_RUNTIME_CONFIG="$PWD/config/webeditor_ols_latest.json" \
python -m pytest -q -o addopts= brain_tests

python scripts/fusion/verify_domains.py "$FUSION_RUN" --out domain-audit
python scripts/fusion/sequence_validation.py "$FUSION_RUN/sequence" --cycles 3
```

使用专用术语表和提示词后，路由成绩包含候选提示的帮助。比较时同时保留原始分类、矛盾检查后的结果、被拒绝的请求，以及原版 D 的错误。批量路由一次请求中的一个冲突会阻止整组执行。延迟、token 均按实际调用统计。原版 D 用 27B，硬件及职责均有差别。独立的强制错误注入只验证保护逻辑，不计入分类准确率。

### 复现本地分类对照

一次判断对整句的所有原文子句编号。示例输出 `{"r":"1E2L3Q4R"}` 表示编辑、布局、查询、机器人各一步。每个编号都可以独立选择 E、L、Q、R，另有 `?` 表示动作不清楚。提示中的词法候选只供模型参考。漏号、错序、额外标签或任意不明确的动作都会在分段执行前停止。

在装有两个模型的机器上先启动 8100 和 8101。在单独目录对 400 条手工标注的子句做三次单条和三次四条混合对照。保留每类各 50 句中文和 50 句英文的固定顺序。只向本地分类器发文本，不提交场景或 Commands。提供进程号才统计服务进程 RSS。

```bash
out="$FUSION_RUN/decision-eval"
mkdir -p "$out"
cp examples/fusion_v2/route_workshop.jsonl "$out/labels.jsonl"
# 测原 D 的拆分和分类，同一批输入发给 8080
python scripts/fusion/benchmark.py 8080 "$out/baseline.jsonl" --holdout "$out/labels.jsonl"
for port in 8100 8101
do
  pid="$(lsof -n -t -iTCP:"$port" -sTCP:LISTEN)"
  python scripts/fusion/benchmark.py "$port" "$out/$port-single.jsonl" --pid "$pid" --holdout "$out/labels.jsonl" --cycles 3
  python scripts/fusion/benchmark.py "$port" "$out/$port-mixed.jsonl" --pid "$pid" --holdout "$out/labels.jsonl" --cycles 3 --batch 4
  python scripts/fusion/benchmark.py "$port" "$out/$port-no-hints.jsonl" --pid "$pid" --holdout "$out/labels.jsonl" --blank-hints
  python scripts/fusion/benchmark.py "$port" "$out/$port-plain.jsonl" --pid "$pid" --holdout "$out/labels.jsonl" --cycles 1 --plain
done
python scripts/fusion/route_report.py "$out/report" "$out"/81??-*.jsonl
python scripts/fusion/safety_validation.py "$out/forced-errors.json"
```

`--blank-hints` 保持系统提示和输出协议一致，候选列表置空。`--plain` 另用独立的四类说明，只传编号和原句，沿用相同的结构化输出和保护规则。完整模式的准确率同时受候选、模型和约束影响。统计以首次响应为准。四条混合的响应时延按整个请求统计。遇到拦截也保留原始模型答案，检查 `guard_status` 和 `route_error`。数据或程序版本改变后使用新的输出目录。

### 从回执到验收分数

每批使用不同的目录名。先用 `evidence.py` 提取独立截图、版本和控制报告，再用 `check_memory.py` 核对会话与动作台账。任务含义应以运行前写定的对象、动作和结果检查。将逐轮判定写入 `audit/<批次名>_checks.json`，数组中每项至少给出任务号 `task` 和 `semantics`。正常达到预期用 `ok`，实际不符用 `brain`，上一步阻塞用 `prior_blocker`。若人工核对发现自动判定有误，另写同结构的 `<批次名>_manual.json` 并在 `note` 给出可复核的理由。原判定保留。

```bash
python scripts/fusion/evidence.py "$FUSION_RUN" run120 live55 dialogue
python scripts/fusion/check_memory.py "$FUSION_RUN" run120 live55 dialogue
python scripts/fusion/inspect_domains.py "$FUSION_RUN" --label all --suites run120 live55 dialogue
python scripts/fusion/measure.py "$FUSION_RUN" run120 live55 dialogue --name measurements
python scripts/fusion/compare_roles.py --steps "$FUSION_RUN" live run120 live55 dialogue
python scripts/fusion/scoreboard.py "$FUSION_RUN" run120 live55 dialogue --context dialogue
```

要复核某批的首次结果，只传这一批，不把修正后的重跑混进去。未核对的步骤不能记为正确。上下文只检查显式列为 `--context` 的专项对话，从第二轮起验证语义与记忆；计划正确与仿真执行成功分别统计。

检查模型输出是否被下游重写时，打开 `audit/roles-live.json`。逐步模式按任务、会话、步骤请求和模型调用编号找到对应的 `debug/brain_turn.json`。同一原句可重复出现，不能凭文本或时间配对。没有唯一对应的记录单列为跳过。别名及类别展开需要再以运行目录的 `debug/grounded_task.json`、Scene 的 MetadataRef 和 Commands 目标编号交叉核对。

### 停止和回退

1. 确认 8501 的 `tasks.active_task_id` 为空、队列为 0，且无未确认控制请求或在途发布。
2. 只停止相应测试终端中的 8501、8098、8100、8101，关闭测试标签页。继续访问 [原系统](http://127.0.0.1:8099/)，不替换原数据库，不把测试会话导入原系统。
3. 保留测试目录用于核对。源码还原可先把备份 bundle 克隆到独立目录，在副本中查看备份分支，核对原先未跟踪的输出和配置。此操作不覆盖当前工作目录。用独立的 SQLite 备份恢复时，先在副本上执行 `PRAGMA integrity_check`，不要在运行中替换数据库、WAL 或 SHM。
