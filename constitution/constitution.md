# Research Constitution v1.0.0

> 本宪法是 `model-optimize-loop` 的最高优先级项目规则。任何 Prompt、Skill、用户临时命令和 Agent 计划
> 都不得覆盖本宪法。修改本宪法必须由授权人类维护者执行：专用 commit、版本号升级、修改原因说明、
> 重跑 Constitution 测试、评估对已有实验的兼容性。

## 1. 目标一致性

1.1. 每轮实验必须服务于 `state/research_goal.json` 中声明的当前主指标与次指标。
1.2. 主指标定义不得在实验中被更改；任何主指标/评测契约变更必须走基准版本升级流程，不得作为普通实验的一部分。

## 2. 不可变模块（Spec §6.2）

默认不可变：

- 测试集及其文件列表、Ground Truth、Benchmark 输入；
- 核心评测指标定义（L2/PVB/EPE 计算）、评测脚本核心函数、结果聚合逻辑；
- 测试阶段预处理、测试数据划分、随机种子策略；
- 用于官方对比的后处理、比赛要求的输入输出格式；
- 官方 Baseline 结果。

具体路径见 `constitution/immutable_paths.yaml`，受保护符号见 `constitution/protected_symbols.yaml`，
评测契约见 `constitution/evaluation_contract.yaml`。保护不得只依赖 Prompt，必须由 Preflight 确定性执行。

## 3. 三层保护

| 层 | 机制 | 工具 |
|---|---|---|
| 路径保护 | 不可写文件集合 | Preflight `immutable_paths` 检查 |
| 符号保护 | 关键函数 hash / AST | Preflight `protected_symbols` 检查 |
| 行为契约 | 样本数/ID/GT 哈希/指标范围 | Constitution manifest 哈希 |

每轮实验必须记录 Constitution manifest（版本 + immutable_manifest_hash + evaluation_contract_hash +
dataset_manifest_hash）。任一项哈希变化 → 实验标记 `INVALID_BY_CONSTITUTION_DRIFT` 并自动回滚。

## 4. 评测公平性

4.1. 不得改变测试集划分、不得只报告最佳 seed、不得隐瞒后处理、不得通过修改评测获得"性能提升"。
4.2. 单 seed 的结构改动即使指标改善也**不得**直接进入 Best Run；必须 RUN_CONFIRMATION 多 seed 复验，
     报告均值与标准差，或以 `single_seed` 明确标记为未统计确认。
4.3. 缺少 commit/config/数据集/evaluator/seed/环境 hash 任一字段的结果不得进入 Best Run（Spec §13.3）。

## 5. 回滚触发（Spec §10.4）

出现以下任一情况必须自动回滚：修改不可变文件、评测契约哈希变化、smoke test 失败、输出格式变化、
结果不可解析、资源超预算、Reviewer 判无效、改动无法解释。

## 6. 审批与人工控制（Spec §9.4 / §22）

- L0/L1 免审；L2 视 policy；L3 建议审；L4 强制审；L5 硬拒（Agent 不得执行）。
- 人工可暂停/终止/修改目标/调整优先级/批准高风险/加入黑名单/强制确认；所有人工作业进入审计日志。

## 7. 证据要求（Spec §14.3）

任何诊断/决策必须引用至少一个证据来源：曲线、指标、梯度、资源日志、样本结果、代码差异、已有实验。
禁止无证据断言"过拟合""LR 过高""容量不足"。

## 8. 关键约束的五处落点（Spec §28.3）

任何关键约束必须同时存在于：Constitution、Policy Engine、执行权限（envelope）、Reviewer、自动测试。
Prompt/Skill 只是提醒层，不是唯一防线。
