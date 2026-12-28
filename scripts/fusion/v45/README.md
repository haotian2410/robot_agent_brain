# Brain V4.5 单 Task 隔离实验

目录只实现离线规划、评测与预览。没有控制调用或生产服务注册。三个运行模式均不能把这里的输出交给执行器。需要完整规划时返回 `fallback` 和原因。

## 复查本次记录

在仿真 Brain 仓库根目录运行。保留历史图像路径，使用本地集成环境。评分不依赖正在运行的模型。

```bash
export R="$PWD/var/fusion-v45/20261226-225315"
export V="$PWD/scripts/fusion/v45"
export PATH="$HOME/miniconda3/envs/robot_agent_integ/bin:$PATH"
export PYTHONPATH="$V:$PWD/src:$PWD/scripts/fusion"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2 PYTHONDONTWRITEBYTECODE=1
python "$V/benchmark45.py" audit
python "$V/report45.py"
bash "$V/excel45.sh"
```

报告从原始结果重算。人工审阅说明只绑定相同汇总指纹。模型响应、分类记录、分组首测和审核资料分别保存在 `single_task`、`classification`、`scene_memory` 和 `visual_placement`。主表“填参证据”和“预览文件”按实验目录解析。案例编号 E 为正例，N 为干扰，D 为开发。各模式使用本帧编号，解码后再与独立标注比较。预览目录中保留了误收样本以便定位问题。

## 本地单条试验

使用前述环境变量。启动、停止都只作用于本实验的进程。下列复测仅需要分类服务。Stanza 的中英文 CPU 依赖和模型下载到本次目录下的 stanza，未安装到 Brain 的运行环境。

```bash
bash "$V/serve.sh" embed &
# 等待 8150 端口健康检查成功
curl --noproxy '*' -fsS http://127.0.0.1:8150/health
python -m pytest -o addopts= -q -p no:cacheprovider "$V/graph_tests.py" "$V/test_live45.py"
python "$V/stop45.py" 8150
```

`live45.OneTask` 的每个实例对应一个会话和一个规划分支。需要实时盘点或点位规划时另起 `bash "$V/serve.sh" 27b`，使用本机隔离端口 8157。候选生成路径分别使用 `06` 的 8156 和 `4b` 的 8154。不要同时在一张卡上装入超出可用显存的模型。停止时只传给 `stop45.py` 本次启动的端口。4B 临时权重已清理，下载与校验清单见 weights.json。重新运行 4B 前用 `python scripts/fusion/v44/storage.py Qwen3.5-4B`，结束且进程退出后用同一脚本的 clean 命令清理本次清单中的临时权重。

```python
from live45 import OneTask
from graph_frames import photo

with OneTask('offline-demo-01', 'real', arms=1, model='stanza', classifier='single') as agent:
    frame = agent.observe(photo('R033_079'), version=1, camera_id='top')
    # 仅为演示注入离线回执。没有可靠手部反馈时保留 unknown。
    agent.graph.feedback('simulated-status', frame['observation_id'], 'success',
                         hands={'arm1': 'empty'})
    print(agent.turn('拿起杯子', 'demo-request-1'))
```

每个新画面都要传递新的单调版本。新试验使用新的会话标识。相机发生运动时传 `camera_moved=True`。控制反馈的位置、机构和手部引用都使用稳定实体号。同一时刻导出使用画面局部号。预测和回执分开持久化。修改、指代和已有待处理目标由调用方传 `pending`、`continuation`，走原有完整规划入口。纯仿真由调用方提供当前压缩对象表、对应图片和带观测版本的持物证据。视觉模式禁止传外部仿真对象表。

## 重新采集

保留原始目录，另建同级运行目录，设置新的 R。复制原有 baselines 下的旧分类头及 weights.json。单次实验需要在 single_task 中准备 dev、eval 和 negative 三份冻结文件与源图片，详见 [场景说明](../../../var/fusion-v45/20261226-225315/single_task/README.md)。新环境可调用 `python "$V/stanza_setup.py" "$R/stanza"` 准备 CPU 依赖。复用本次安装时设置 STANZA45_HOME 为原实验的 stanza 绝对路径。

1. 启动 8150 后运行 `heads45.py fit dev eval negative`。真值、视觉使用各自的向量模板，两个分类头共享同一模板的结果。重叠检查记录在 classification。不要将正式样本追加进训练。
2. 8157 可用时运行 `inventory.py`，位置参数传去重后的 RGB 路径。也可传入包含绝对图片路径数组的 JSON 给 `repair_capture.py`。只有无有效结果的协议失败会得到一次重试。再用 `benchmark45.py audit` 核对冻结输入。
3. 每个生成模型分别执行 `params45.py 06 10 symmetric` 和 `params45.py 4b 10 typed`，人工核对后各将 10 改为 30。参数对应模型名、开发样本数和输出目录标签。正式评分复用已冻结提示词，早期探索版本仅存于原始请求。
4. 分别运行 `benchmark45.py stanza eval negative`、`benchmark45.py 06 eval negative`、`benchmark45.py 4b eval negative`。各自服务就绪后用 `perf45.py` 加一个填参器名称逐一计时。时间抽样和准确率批量测试独立。
5. 使用 8157 运行 `spot45.py`。状态专项依次执行 `graph_frames.py "$R"`、`graph_replay.py "$R" --live`、`graph_latency.py "$R"`。状态图对照回放会重建本次分组状态，只在新目录采集。
6. 所有数据到齐后使用前述报告命令。若新目录无人工审阅注释，只输出机器汇总。对应实验环境的静态图由 `architecture45.cjs` 生成，需使用本机 Codex Node 依赖。
