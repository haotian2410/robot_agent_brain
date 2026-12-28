# 纯仿真多轮编辑实验 V4.8

这是离线单会话实验。入口仅为当前进程中显式启用的 `policy48.activate()`，不作为在线服务的并发中间件使用。进程补丁有作用域，每个分片使用独立数据库、事务目录和会话。真机与仿真真实模式继续使用原入口。禁止发送控制动作。

## 改动范围

* `policy48.py` 沿用 V4.7 的单次 C+D 读取器。任务未完成时投影可用的候选选择、重试、目标修订和放弃待办。对一次新增后的有效单实例角色，公开原参照物与新增实例两项，内部映射到当轮可用的历史引用。只有模型确定的语义角色进入授权和执行。
* `candidates48.py` 为同一任务的待选对象提供局部句柄。颜色和空间限定必须在原候选集内唯一对应，模型选择和证据不一致就提问。编辑前的颜色用来筛选，编辑后的颜色用来检查修改结果。原始动作、作用范围和已完成步骤不随选择重写。
* `evidence48.py` 给已有编辑理解协议增加缺失对象的结构化诊断。只从本会话最近一次无实际变更的回执恢复目标，在场景、版本、资产目录、步骤和授权一致时才可用。原样重试核查实例。更换目标时旧名称只留在历史证据，生效指令里只有新目标。复用原有字面证据和资产名称边界，不训练新分类器。任务库与已发布回执按同一个结果核对。
* `cohort48.py`、`replay48.py`、`score48.py`、`fastreg48.py` 仅用于取样、模拟用户、隔离复测和评分。策略代码不读取测试编号、期待值、预写答句或测试集。新增编辑角色受限于单步。系统拒绝或权限不明时不盲目恢复动作。

## 运行

在 Brain 仓库根目录操作。依赖本机 V4.6 R3、V4.7 的已冻结测试数据、模型和同一 Python 环境。
运行前给新的测试指定两个未使用的目录，避免把新执行写入历史实验。下列命令假定本机实验端口 8160 和 8167 空闲。启动器遇到冲突会退出。

```bash
stamp=$(date +%Y%m%d-%H%M%S)
export W="$PWD/var/fusion-v48/$stamp"
export F="$PWD/var/fusion-v46/$stamp-cd48-r3"
bash scripts/fusion/v48/prepare.sh
source scripts/fusion/v48/env.sh
python "$D/cohort48.py"
python -m pytest -p no:cacheprovider --basetemp="$W/checks/suite" "$D" "$D47/test_policy47.py"
python "$D/score48.py" --check
python "$D/fastreg48.py" --check-inputs
bash "$D/local.sh" > "$W/logs/local.log" 2>&1 &
owner=$!
trap 'touch "$W/logs/stop"; wait "$owner" || true' EXIT
until test -f "$W/logs/ready"; do kill -0 "$owner" || exit 1; sleep 2; done
python -u "$D/replay48.py" --workers 2 --shard 0 > "$W/logs/a.log" 2>&1 &
first=$!
python -u "$D/replay48.py" --workers 2 --shard 1 > "$W/logs/b.log" 2>&1 &
second=$!
wait "$first"
wait "$second"
python "$D/score48.py"
python "$D/fastreg48.py"
touch "$W/logs/stop"
wait "$owner"
trap - EXIT
```

同一次实验恢复时保留 W、F 和分片数，跳过首次准备命令。代码、权重和输入摘要都匹配才可复用原记录。旧版失败复测只反映定向修复能力。通过样本是小规模回归对照，不能外推全量准确率。

## 验收约定

原两轮和一次系统澄清后的用户补充分别计分。原两轮失败不能由内部重复读取 C+D 消除。额外回答是独立用户轮，每轮至多调用一次 C+D。只有明确的澄清问题且未发生错误写入时才可发预先确定的答句。目标一直不存在时，重新确认缺失且不改变场景是正确处理。不会把缺失和取消计为完成搬运或编辑。

本次报告及两次校验的证据在 `var/fusion-v48/20261227-201750/`。该目录的 `frozen/` 保存首次实测源码，`staging/` 保存加固后的校验器。两个版本的摘要不同，不能共用原执行锁。最新代码请在新目录运行。
