# V4.5 单次抓放实验

实验只在 `scripts/fusion/v45/grounding` 中加载，入口是 `GroundedPreview`。服务没有注册这个入口。只输出不可执行预览，不写生产会话，不连接控制端。

## 代码和证据

| 模块 | 用途 |
|---|---|
| `policy.py` | 读取 R2 分类器。纯仿真抓放要求任务头和领域头一致，允许分差互补。保留否定、非操作意图和不独立任务的拦截。 |
| `slots.py`、`names.py`、`terms.tsv` | Stanza 分析一次。绑定源物和参照物，核对动作、选择条件和区域修饰。用当前帧名称与训练语料整理的双语词表建立索引。 |
| `registration.py`、`regions.py`、`local.py` | RGB 轮廓校框、候选区域、单次局部视觉确认和观测级缓存。局部模型只见物名与局部图块。 |
| `runner.py` | 沿用持物、前置条件、预测台账和重复请求处理。调整框仅用于当次只读视图。局部疑似新实例必须先由独立观测确认。 |
| `samples.py`、`sim_samples.py`、`blind.py`、`external.py` | 首批实拍、独立仿真场景、两次留出实拍。图像标注只用于评判。`challenge.py` 与 `absence.py` 生成干扰和缺物对照。 |
| `replay.py`、`timing.py`、`field.py` | 冻结参数回放、交错性能测量、独立会话入口。首次输出、缓存与重新推理分别保存。 |
| `region_audit.py`、`modifier_probes.py` | 兼容性复核。四个方向的区域、对象修饰和歧义三种情况独立计分。 |
| `results.py`、`paired.py`、`verify.py` | 主统计、同题耗时与复核收益、逐份交接包和状态核验。 |
| `workbook.py`、`gallery.py` | 对照表与本地查看器，无需联网。 |

## 查看本轮结果

在 Brain 目录中使用以下环境。`R` 和 `T` 是已有只读实验，`Q` 是本轮证据。新测试应另建输出目录。`B` 仅提供既有公开数据图片，不使用真机服务。

```bash
cd /home/cscvlab/lht/robot_agent_brain
export PATH="$HOME/miniconda3/envs/robot_agent_integ/bin:$PATH"
export V="$PWD/scripts/fusion/v45" R="$PWD/var/fusion-v45/20261226-225315"
export T="$PWD/var/fusion-v45/20261226-234132" Q="$PWD/var/fusion-v45/20261227-002752"
export M="$V/grounding" B="$PWD/../robot_agent_real/runs/decomposition_audit/20261216-174720"
export D="$PWD/scripts/fusion/v44" PREV="$PWD/var/fusion-v44/20261226-131101"
export W="$V/transfer" STANZA45_HOME="$R/stanza" S="$PWD/src/robot_agent_brain"
export PYTHONPATH="$V:$PWD/src:$PWD/scripts/fusion" OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=1
export PYTHONDONTWRITEBYTECODE=1 TRANSFER_ENDPOINT=8150 V45_TEST_ROOT="$Q/runtime"
sha256sum -c "$Q/baseline/files.sha256" "$Q/baseline/labels.sha256" "$Q/baseline/extra.sha256"
(cd "$Q/baseline/scored/grounding" && sha256sum -c "$Q/baseline/final.sha256")
(cd "$M" && sha256sum -c "$Q/baseline/verified.sha256")
python -m grounding.verify
```

`report.md` 给出统计口径。`case_review.html` 可直接用浏览器离线打开。`comparison/field*.json` 保存普通抓放及缺物对照，`audit/scope/independent.json` 保存区域补测。`runtime/field` 中每个会话只允许生成 `commands.preview.json`。记录中 `proof` 指向当前机器的完整证据目录。

冻结时刻的九个核心文件保存在 `baseline/scored/grounding`。`baseline/axes/grounding` 是正交方向兼容性版本，`baseline/scope/grounding` 是修饰关系版本。当前代码包含名词复合修饰的补充支持。`audit/regions`、`audit/scope` 与 `audit/modifier-*.json` 分开记录，均不覆盖首次成绩。

## 新开验证目录

已有实验用的是本机 `robot_agent_integ` 环境、V4.5 的 Stanza 语言包和 R2 权重、OLS 静态资源、本地 llama.cpp 与现有两个模型文件。仅在需要新推理时启动隔离模型。脚本分别检查 8150 和 8157 端口，任一被占用则停止启动，不停原服务。

如下用已冻结的标注和原图做独立复核。原图路径、场景和人工标注保留在原位置。复用首次全局表用于比较，局部请求与选点会独立调用。需要从新图建表时，仅复制 `probes` 中的 JSON 到新目录，使用 `python -m grounding.global_frames sim real blind external` 生成新全局表，先不复制 `photos`。

```bash
export EVIDENCE="$Q"
export Q="$(mktemp -d "$PWD/var/fusion-v45/grounding-check.XXXXXXXX")"
export V45_TEST_ROOT="$Q/runtime"
mkdir -p "$Q/probes" "$Q/runtime" "$Q/logs"
cp "$EVIDENCE"/probes/*.json "$Q/probes/"
cp -r "$EVIDENCE/photos" "$Q/photos"
bash "$M/with_model.sh" embed bash "$M/with_model.sh" 27b bash -ec '
    python -m grounding.cache sim real blind external challenge absence
    python -m grounding.replay round2,role_check,combined,terms,aligned,final eval sim real blind external negative challenge holdout absence
    python -m grounding.field
    python -m grounding.field --external
    python -m grounding.region_audit --scope field replay summary
'
```

独立跑最新实现时使用上面的命令。需要重复首次冻结的参数回放时，把 `$EVIDENCE/baseline/scored` 放到 `PYTHONPATH` 首位，新建独立目录后运行。计算量较大的 `grounding.timing`、`grounding.stability`、`grounding.preview` 需按该顺序独立运行，每个命令不带参数跑首批，再带 `--external` 跑最后一批。`grounding.repro` 只复查局部请求的服务端提示词缓存。重新推理可能与首次分歧，首次结果仍按其原始版本保存。

## 校验与解释

- 全量输入覆盖该轮实验目录中的固定样本。原 150 条含三种模式。普通抓放预览由 100 条原题、48 条新仿真和 128 条新实拍组成，仿真样本按真值与相机分别计分。
- `grounding.field` 为每条指令创建独立会话，使用模拟确认的空手状态。`grounding.timing` 的同帧重复测量不替代跨轮状态图测试。
- 首次 27B 全局识别、局部请求和二维选点分开计时。评价程序在结果形成后才读评分框。`match_local` 和 `grade` 复用原协议。
- 仅当请求命中后无需新增身份、无需重新观测且完成预览，才算生成结果。能生成不保证语义正确。查看错例时先比较原图、评分框、模型框和用户原句，再检查是否误分词、漏检、定位偏移或别名误绑定。

## 视觉 Task 审核入口

选用 `grounding.review.runner.PointReview`。它只适用于 `real` 与 `sim_vision`。纯仿真继续使用 `GroundedPreview`，旧的严格预览和校验器保持独立。两者都不会向控制端发送指令。使用上文环境变量和隔离端口 8150、8157，示例如下。

```python
from grounding.review.runner import PointReview
from shared45 import digest

with PointReview(session_id, "real", arms=1) as brain:
    frame = brain.observe(rgb_path, version=1, camera_id="top")
    # 仅用于隔离测试。真实持物状态必须来自当次可信反馈。
    brain.graph.feedback("mock-initial", frame["observation_id"], "success",
                         hands={"arm1": "empty"})
    task = brain.turn(instruction, request_id)
    if task["status"] == "review_required":
        path = brain.dir / "reviews" / digest(request_id) / "task.review.json"
        print(path)
    else:
        print(task["reason"])
```

按会话持久化，下一次观测使用递增版本。不可在一次运行中把同一请求号用于不同指令、图片或估点设置。任务默认只在缺框但存在弱证据、或需要最终落点时请求 VLM，完全未观测的对象保留语义。若要对比补估点，可在 `turn` 中另传 `estimate_missing=True` 并使用新请求号。所有审阅文件均保持 `executed=false` 和 `dispatchable=false`。状态未知、图像变化、任务语义不清或需要前置操作时仍退回完整规划。

| 模块 | 用途 |
|---|---|
| `review/slots.py` | 复用现有 JEV 与 Stanza。绑定失败时从同一份解析中独立保留各角色的名词短语和条件。 |
| `review/inventory.py` | 从同帧识别结果中分开有效实例和无有效框的弱提示。后者不写入物体图。 |
| `review/points.py` | 一次请求覆盖待估对象和放置点，允许返回空值。 |
| `review/runner.py` | 当前帧、持物和重复请求核对，独立生成审核包。 |
| `review/contract.py` | 交接 JSON Schema 和证据一致性检查。 |
| `review/bench.py` | 复用首帧观测表的隔离批测。额外用两张原图重走全局感知。 |
| `review/recheck.py` | 仅用于此次已有 `verified` 记录的版本对照。复核各次解析及角色输出，变化项重新实测。 |
| `review/report.py` 与 `review/tables.py` | 汇总本轮已归档的首次结果、复核与补估点记录，构建审核交接统计。 |

对已有证据执行下列核验。第一条只做差异检查。批测读取本轮限定数据，只有在需要新跑的隔离目录里才启动两个模型。

```bash
python -m grounding.review.recheck
python -m grounding.review.report
python -m grounding.workbook
R="$Q" bash "$V/excel45.sh"
bash "$M/with_model.sh" embed python -m pytest -o addopts= -q -p no:cacheprovider "$M/review/test_review.py"
# 新实验需先配置隔离 Q 和准备与本轮相同的 probes、photos，再执行
bash "$M/with_model.sh" embed bash "$M/with_model.sh" 27b python -m grounding.review.bench
```

生成结果见 `$Q/review_points/control_handoff.md`、`$Q/review_points/task.review.schema.json`、`$Q/review_points/examples/`、`$Q/review_points/summary.json`。交接覆盖率、身份确认情况、物理控制结果分别记录。本轮不按人工框的重合程度给审核包判分。
