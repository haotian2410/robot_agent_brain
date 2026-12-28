# V4.9 纯仿真多轮实验

只在隔离的 LocalLab 进程内启用。加载仿真场景、OLS 和历史测试的冻结副本，不部署 Web 服务，也不接控制端。依赖 V4.6 R3、V4.7 和 V4.8 的本地实验存档，路径在 env.sh 中。进程内临时适配器按会话使用，不可加载到多线程正式服务。

## 做法

- receipts49.py 从同一会话最后一笔已提交的单对象编辑提取角色。要求回执、现场和版本匹配。记录新增实例与原参照物，或者此前操作的主体及同款剩余集合。只有余下唯一成员时才提供该角色。跨会话、失效现场或未完成任务不能借用这些结果。
- policy49.py 在同一轮 C+D 中让模型选择变更类型和角色。只有结果对象唯一且改动完整时才直接生成受限的编辑计划。成功的旧操作不会重发。切换失败目标时保留已经有证据的字段。其余需求沿用已有 U 和绑定流程。
- 颜色变更授权同时约束属性、实例及原句证据。删除继续校验当轮授权、否定和排除。提交前从临时场景复核实际变化范围。未确定的引用可以澄清。没有增加第二次 C+D。
- vocabulary49.py 从目录已注册的复合词派生等价拼写，处理分词把动词和结果颜色合成一个词的情况。没有资产名单或测试编号分支。

## 重跑

从 Brain 仓库根目录运行。请使用独立输出路径，确保 8160、8167 空闲且 GPU 容量足够。prepare.sh 仅首次运行。已有记录会按输入及代码摘要验证，禁止覆盖异版结果。

```bash
set -eu
stamp=$(date +%Y%m%d-%H%M%S)
export W="$PWD/var/fusion-v49/$stamp"
export F="$PWD/var/fusion-v46/$stamp-cd49-r3"
export PYTHONDONTWRITEBYTECODE=1
bash scripts/fusion/v49/prepare.sh
source scripts/fusion/v49/env.sh
python "$D/cohort49.py"
python "$D/score49.py" --check
python "$D/fastreg49.py" --check-inputs
python -m pytest -p no:cacheprovider --basetemp="$W/checks/tests" "$D" "$D48/test_policy48.py" "$D48/test_candidates48.py" "$D47/test_policy47.py"
bash "$D/local.sh" > "$W/logs/model.log" 2>&1 &
owner=$!
trap 'touch "$W/logs/stop"; wait "$owner" || true' EXIT
until test -e "$W/logs/ready"; do kill -0 "$owner"; sleep 2; done
bash "$D/run.sh" priority
bash "$D/run.sh" rest
python "$D/fastreg49.py"
python "$D/report49.py"
```

定向 15 组先跑。第二阶段先检查定向组的回执，再跑其余 185 组。按原 200 组统计，允许系统提出问题后额外补充一次，补充文本在模型测试前冻结，结果独立列出。每次输入都检查重复请求、提交次数及 C+D 调用数。两条快路单独复测，拒绝时停止，不让生成模型补答，以便逐项核对受理和结果是否变化。

## 这次验证的边界

改色和删除共用回执投影，保留对象原始身份、资产类别和上一轮实际改动。候选角色的可见性和操作权限分开判断。不能从未检测到排除词推出用户要改原对象。对涉及保护对象的删除、可能包含新位移的复杂句，直接保留完整的 C+D 语义结构，不在模型输出后重新调用 C+D。删除仍由既有授权链校验。

[本轮结果](../../../var/fusion-v49/20261227-215640/report.md)包含 15 组定向复测、原始 200 组场景和 950 条快路配对核对。另有[独立重新推理的 15 组](../../../var/fusion-v49/20261227-215640/live15.md)。上面的复现命令默认实际推理，不读取历史生成答案。实验留存的差异回归采用外部测试记录器，代码位于各输出目录的 checks 中。仅同组同轮、模型、请求顺序和请求内容完全一致时复用模型响应，重跑对象绑定、事务、校验和评分。分数反映同题回归，不能用缓存回放的毫秒数衡量在线速度。

如仅做只读核对，请先设置独立的临时 pytest 目录。不要直接用已有实验目录重新跑服务。重新计分和诊断应另存结果，避免覆盖当时的请求核验信息。
