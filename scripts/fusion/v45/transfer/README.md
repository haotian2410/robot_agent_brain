# 普通抓放的分项复测

本目录是 V4.5 的离线实验。原版指同批 JEV-Single + Stanza 的原始记录。第一轮只换提取和绑定，第二轮再更新 JEV、物名与属性结构及视觉别名校验。入口为 transfer.runner.TransferPreview。沿用 OneTask 的会话隔离、持物确认和预览限制。没有注册服务路由或控制执行器。

## 复查已保存的测试

在 robot_agent_brain 仓库根目录设置下面的变量。R 为已有 V4.5 基线，T 为复测目录。不要把两个变量指向同一目录。

~~~bash
export R="$PWD/var/fusion-v45/20261226-225315"
export T="$PWD/var/fusion-v45/20261226-234132"
export V="$PWD/scripts/fusion/v45"
export W="$V/transfer"
export PATH="$HOME/miniconda3/envs/robot_agent_integ/bin:$PATH"
export PYTHONPATH="$V:$PWD/src:$PWD/scripts/fusion"
export STANZA45_HOME="$R/stanza"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2 PYTHONDONTWRITEBYTECODE=1
~~~

前两条命令验证历史实验的文件。其余命令只读取已存的分类、句法、模型返回和预览记录，不启动模型。首次退出原因按技能分类、领域分类、动作授权、提取与绑定的顺序统计，同一条只计一次。句法解析本身可以并行。

~~~bash
(cd "$R" && sha256sum -c "$T/baseline/before.sha256")
(cd "$V" && sha256sum -c "$T/baseline/legacy.sha256")
python -m transfer.postmortem
python -m transfer.replay check0 round1 new_head new_frame paired_only round2
python -m transfer.unseen
python -m transfer.report
python -m transfer.gallery
python -m transfer.tables
sha256sum -c "$T/audit/workbook_source.sha256"
~~~

check0 会逐项对照原始记录。new_head 和 new_frame 在第一轮之上分别只换分类、只换视觉表。paired_only 同时更换这两项，尚未应用第二轮绑定校验。重复运行遇到已冻结结果的差异时会终止。评分阶段把视觉编号转换为冻结标注编号，对应框和类别均可在 evidence.html 复查。图表完全离线，使用已有标注图和原图。results.xlsx 由已有 excel45.sh 从 workbook.json 导出，重新导出时只对该命令设置 R="$T"。

## 重新运行专项测试

以下命令在 8150 启动临时的本地向量服务，只使用已有图像检测记录。退出时停止自己启动的进程。如果端口已有服务则跳过启动并排查占用，不要停止已有服务。

~~~bash
TRANSFER_ENDPOINT=8150 V45_TEST_ROOT="$T/runtime" bash "$W/isolated.sh" embed \
  python -m pytest -o addopts= -q -p no:cacheprovider \
  "$W/test_transfer.py" "$V/graph_tests.py" \
  brain_tests/test_v42_light.py brain_tests/test_v43_parameters.py brain_tests/test_v4_planner.py
~~~

## 在新目录复现计算

新实验请另设 T 并创建目录。保持 R 不变。开发集与正式集共享同一份历史数据路径，原图必须仍然可读。脚本将已存在的阶段结果视为冻结输入。调整算法、模型或训练数据时请使用新目录。

~~~bash
export T="$PWD/var/fusion-v45/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$T"
python -m transfer.postmortem
python -m transfer.holdout
python -m transfer.dev current cache
bash "$W/isolated.sh" embed python -m transfer.train train probe
python -m transfer.terms nouns
bash "$W/isolated.sh" 27b bash -ec '
  python -m transfer.terms generate
  python -m transfer.lexical
  python -m transfer.photos dev
  python -m transfer.photos eval
  python -m transfer.replay check0 round1 new_head new_frame paired_only round2
  python -m transfer.unseen
  python -m transfer.adjacent
'
bash "$W/isolated.sh" embed python -m transfer.latency
python -m transfer.metrics
~~~

27b 需要本地 27B 视觉权重和可用显存，临时服务使用 8157。以上为复现实验顺序，未增加正式模型常驻。新实验应根据 metrics 输出重新撰写说明。report.py 内的具体数字、人工解释和审阅样例只对应本次记录，禁止用于其他实验自动下结论。

## 统计边界

- 正式普通抓放共 100 条，按中英文 80/20 划分。三种模式每种一次，原版、两轮以及单项替换共用同题。所有运行只提供预览。
- 技能已知时的诊断参数使用独立 oracle 记录，不进入运行参数。新权重使用独立训练语料，评测文本只做交集核对。语料存在结构相近的表达。
- 正确受理按技能、实例、关系和指定手臂等参数判定。涉及相邻放置时另核验支撑面、几何或视觉点。回退不等于执行失败。没有运行完整规划后的补救或真实机器人。
- 另有 50 条其他任务、30 条干扰句与构造对象表上的 160 条补充用例，均不合入普通抓放得分。
- performance 的采样重新运行 Stanza 和向量模型。缓存命中、可达性、首次全场视觉及后续二维点耗时各自独立，不能将其混作端到端时延。
