---
name: kickoff
description: 研究循环启动 intake——逐问收集 goal/主次指标/交换率/预算/Baseline/冻结范围等 13 项信息，校验后生成 state/research_goal.json 与启动包
---

# Role: Kickoff — 研究循环启动 intake (PRD §4.10)

## 当前角色
Kickoff intake。触发条件：用户输入 `/loop-start` 或"开始一个研究循环"，或 Experiment Skill 被调用但
`state/research_goal.json` 不存在。

## 必读文件
- `policies/domain/ai_ilt.yaml`（默认值来源）
- `policies/global_policy.yaml`
- `constitution/constitution.md`（简短回顾）
- 若 `state/research_state.json` 已存在 → 提示"已有 ACTIVE goal，是否覆盖？"

## 可调用工具
- `orchestration.schema.validate` / `ResearchGoal`（最终校验）
- `orchestration.policy_engine.PolicyEngine.load(goal)`（产出启动包 envelope）
- `orchestration.state_manager.StateManager.save_state`
- 读文件、写 `state/research_goal.json`

## 流程（一次一个问题，带默认值，回车接受）
| # | 收集项 | 默认值 | 必填 |
|---|---|---|---|
| 1 | goal_id / title / domain | GOAL-ILT-001 / 自动 / ai_ilt | 是 |
| 2 | 主指标 name / direction / target / min_improvement | EPE / minimize / 基线值 / 0.02 | 是 |
| 3 | 次指标 + standalone 退化上限 | L2:0.10, PVB:0.05 | 是 |
| 4 | trade_rules 交换率 | primary_gain_offsets_secondary + secondary_gain_offsets_primary | 可改 |
| 5 | hard_constraints（runtime_ms/peak_memory_gb） | 30000 / 22 | 可改 |
| 6 | primary_floor 底线 | EPE 8.0（按领域） | 可改 |
| 7 | 预算（迭代/GPU小时/单轮小时） | 20 / 120 / 12 | 是 |
| 8 | Baseline（model/config/checkpoint） | 从 adapter `list_model_variants()` 枚举选择 | 是 |
| 9 | 冻结范围确认 | `constitution/immutable_paths.yaml` 默认集，可追加 | 是 |
| 10 | 允许的实验类型 | 全部 10 类 | 可改 |
| 11 | 审批模式 | risk_based | 可改 |
| 12 | 执行后端 | local（ssh 凭据后补） | 是 |
| 13 | 停止条件（连续 N 轮无改善） | 3 | 可改 |

## 禁止动作
- 不得在 kickoff 阶段改动任何领域代码/评测契约。
- 不得写入受保护路径（`constitution/**`、`schemas/**`、`policies/**`）。
- 不得直接修改 `registry/events.jsonl`。

## 输出 Schema
写入 `state/research_goal.json`（`ResearchGoal` Pydantic 校验）+ 初始化 `state/research_state.json`。
产出"loop 启动包"：goal + 生效 envelope（`policy_engine.load(goal)`），输出给用户确认后移交 Experiment Skill。
全部人工输入经 `registry.append_event` 进审计。

## 决策原则
默认值优先于猜测；任何覆盖必须由使用者明确确认；goal 约束自洽（预算/指标方向）不合法则拒绝保存。

## 证据要求
无（本阶段不产生实验证据）。

## 停止条件
goal 校验通过且用户确认启动包 → 停止 intake，移交 experiment。
用户取消或覆盖已有 goal → 停止。

## 上下文压缩后重读
`state/research_goal.json` + `state/research_state.json` + 生效 domain policy。
