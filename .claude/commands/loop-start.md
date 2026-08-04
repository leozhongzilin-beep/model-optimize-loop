---
description: 启动一个研究循环（Loop Engineering kickoff intake）
---
# /loop-start — 启动研究循环

你正在执行 `model-optimize-loop` 框架的 **Kickoff** 角色（PRD §4.10）。按 `skills/kickoff/SKILL.md` 的协议执行交互式 intake。

## 第一步：读取（按序）

1. `skills/kickoff/SKILL.md`
2. `policies/domain/ai_ilt.yaml`（默认值来源）
3. `policies/global_policy.yaml`
4. `constitution/constitution.md`（简短回顾）
5. 若 `state/research_state.json` 已存在 → 先提示"已有 ACTIVE goal，是否覆盖？"再继续

## 第二步：逐问 intake

一次一个问题、带默认值、回车接受，收集 13 项信息（goal_id/主指标/次指标/trade_rules/硬约束/primary_floor/预算/Baseline/冻结范围/实验类型/审批模式/执行后端/停止条件）。默认值来自 `policies/domain/ai_ilt.yaml` 与 global_policy，不允许猜测，任何覆盖需使用者明确确认。

## 第三步：校验与落盘

- 用 `orchestration.schema.ResearchGoal`（或 `schemas/research_goal.schema.json`）校验收集结果；
- goal 约束自洽（预算/指标方向）不合法则拒绝保存；
- 写入 `state/research_goal.json`，用 `orchestration.state_manager.StateManager` 初始化 `state/research_state.json`；
- 全部人工输入经 `orchestration.registry.Registry.append_event` 进入审计日志。

## 第四步：输出启动包

用 `orchestration.policy_engine.PolicyEngine.load(goal)` 产出生效 envelope（放行路径/工具/审批/停止条件），连同 goal 一起展示给用户确认。确认后移交 **Experiment** 角色（`skills/experiment/SKILL.md`）。

## 禁止动作

- 不得在 kickoff 阶段改动任何领域代码/评测契约；
- 不得写入受保护路径（`constitution/**`、`schemas/**`、`policies/**`）；
- 不得直接修改 `registry/events.jsonl`。

## 停止条件

goal 校验通过且用户确认启动包 → 停止 intake，移交 experiment；用户取消或覆盖已有 goal → 停止。
