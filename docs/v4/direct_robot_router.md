# V4.1 纯仿真单任务快速路由

仅用于 Web AgentService 的 sim_truth 自然语言入口。配置 direct_router_weights 指向二分类权重即启用，删除该配置并取消对应环境变量即可关闭。默认关闭。旧四分类文件保持原样，不能把两个文件互换。

## 配置和复现

需要 V3.1 上下文、V4 规划、B 版精简真值、本地 Qwen3-0.6B embedding 服务和已有四分类权重。以下命令在 Brain 项目根目录、已安装依赖的开发环境中执行。训练输出不得指向已存在的文件。

```bash
export ROBOT_BRAIN_CONTEXT_MODE=v3.1
export ROBOT_BRAIN_ROBOT_PLANNER=v4
export ROBOT_BRAIN_TRUTH_VARIANT=B
export ROBOT_BRAIN_FUSION_ROUTER_URL=http://127.0.0.1:8100/v1
export ROBOT_BRAIN_FUSION_ROUTER_MODEL=Qwen3-0.6B
export ROBOT_BRAIN_FUSION_ROUTER_WEIGHTS="$PWD/var/fusion-v3-refactor/20261221-1706/baseline/06.npz"
python scripts/fusion/direct_router.py var/router/direct.npz
python scripts/fusion/direct_router.py var/router/direct.npz --evaluate "$ROBOT_BRAIN_FUSION_ROUTER_WEIGHTS" --assessment direct_blind.txt > var/router/results.jsonl
export ROBOT_BRAIN_DIRECT_ROUTER_WEIGHTS="$PWD/var/router/direct.npz"
```

已有训练产物时跳过训练和评估，最后一个变量直接指向已验证的文件。环境变量由 BrainConfig.load 在启动时读取。可选 direct_router_margin 默认 0.28，direct_router_domain_margin 默认 0.30，分别约束二分类分差和四分类前两名分差。它们都是模型分数差，不代表概率。

训练读取 examples/fusion_v2 内的 route_labels.txt、direct_domain.txt 和 direct_train.txt。双语配对按整组保留。direct_eval.txt 用于开发，direct_holdout.txt 用于调整前后的防护回放，direct_blind.txt 是冻结后的新评测。标注按独立任务判定，隐含机构操作、跨轮省略、集合及混合任务均标为 standard。

## 运行边界

1. OLS 预设、视觉模式、平台重绑走原入口。会话有未完成任务时，只有显式 new_task=true 才能跳过待续接判断。持物、状态未知、平台初始化、旧 4.1 装配、无机械臂或超过两臂的场景均不走快速分支。既有租约和核验阻塞始终生效。
2. 首轮只传原句给 /embeddings，一次前向计算分别投影到两个读出头。两者均通过，并且现有动作授权、单臂约束允许时，才尝试构造一条原文步骤。低分、超时及无效向量均回到 C+D。
3. 使用当前快照调用一次 U-Robot，在会话激活前用确定性 S 预检。多操作、集合、依赖、歧义、机构容器等回到完整流程一次。明确缺失和能力问题按正常错误路径返回。模型服务不可用时保留错误。预检不下发、不修改现场、不激活或撤销旧任务。
4. 通过后仍重新验证租约、现场摘要和记忆指纹。复用已生成的 BrainTurn，在会话中按原流程绑定和编译。命令导出前逐字段对比预检结果，包括目标、臂、顺序、参数和依赖。前后不一致时中止，不能在执行开始后自动换路线。原检查点、幂等和回执机制继续生效。
5. metrics.direct_router.outcome 为 skipped、standard、direct、fallback 或 provider_error。direct 只表示选中路线，实际是否执行以 executed 和控制回执为准。metrics.model_call_details 记录各次真实调用。direct_router 是首轮小模型，decision_router 是原四分类。回退可能额外消耗一次 U，技术重试也按真实调用计数。语义修订可复用先前的结构化计划。

## 测试

```bash
python -m pytest brain_tests/test_direct_robot_router.py brain_tests/test_fusion_route_readout.py -q
```

切换到正式部署前，还需从现网分布核实正例覆盖率、误入率、控制成功后的指代、失败恢复和额外延迟。样例命中率不能代表线上节省的总耗时。
