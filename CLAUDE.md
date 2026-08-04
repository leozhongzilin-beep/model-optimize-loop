# CLAUDE.md — model-optimize-loop 入口索引

> 本文件是唯一入口索引，不承载全部规则。完整规范见 `PRD.md`、`constitution/constitution.md` 与
> `D:\codesforOpenCode\codes\Loop_Engineering_Specification_v1.0.md`。

## 项目目的

Loop Engineering 框架：在明确目标、科研约束与资源预算下，Claude Code（唯一执行窗口）持续执行
`Observe → Diagnose → Plan → Execute → Evaluate → Review → Learn`，自动优化 AI-ILT 模型
（`codes/lithobench-main`），同时保持目标/约束一致、实验可追踪、代码可回滚、结果可复现、知识可累积。

## 启动时必须读取的文件（按序）

1. `constitution/constitution.md` — 最高优先级宪法
2. `state/research_state.json` — 当前研究状态（goal / best / budget / blacklist）
3. `policies/global_policy.yaml` + 当前 goal 对应 domain policy
4. `state/context_bundle.md`（若存在）— 本轮最小上下文包
5. 当前状态对应的 Skill（`skills/<role>/SKILL.md`）

## 状态文件位置

| 文件 | 内容 |
|---|---|
| `state/research_goal.json` | 目标（schema 校验），kickoff 产物 |
| `state/research_state.json` | 当前状态 checkpoint（best/budget/blacklist） |
| `state/active_run.json` | 每步状态转换更新（断点恢复） |
| `state/context_bundle.md` | 每轮唯一入口文档（context_builder 生成） |
| `registry/experiments.db` | 全部历史实验/指标/决策（SQLite） |
| `registry/events.jsonl` | 追加式审计日志 |

## 禁止直接修改的目录

- `constitution/**`、`schemas/**`、`policies/**`、`state/research_goal.json`、`registry/events.jsonl`
- 领域仓库内的 `benchmark/**`、`kernel/**`、`config/lithosimple.txt`、`lithobench/**`、`dataset/**`、
  `thirdparty/adaptive-boxes/**`、已有 checkpoint/`saved/**`（见 `constitution/immutable_paths.yaml`）

## 当前可用 Skills

`skills/` 下：`kickoff`（启动 intake）、`experiment`（每轮执行协议）、`reviewer`（日常复核）、
`memory`（写语义/情景记忆）、`reporting`（生成实验报告）。

## 任何实验开始前必须调用

- `python -m orchestration.preflight --plan <plan.json>`（或经 Experiment Skill 调用）
- Constitution manifest 校验：`python -m orchestration.preflight --check-manifest`

## 任何上下文压缩后必须重新读取的最小文件集

1. `constitution/constitution.md`
2. `state/research_state.json`
3. `policies/global_policy.yaml` + 生效 domain/goal policy
4. `state/active_run.json`（当前实验计划与状态）

## 关键约定（来自领域 CLAUDE.md，metric_parser/决策必须遵守）

- **L2/PVB 计算必须 LithoBench 标准**：0.5 二值化 ×255 + `torch.norm(p=2)`；评测 pipeline 见
  `lithobench/evaluate.py::evalRaw`。不得用裸 `F.mse_loss` 或未缩放 norm 比较。
- **评测契约 hash 变化 → 实验自动 INVALID**（`constitution/evaluation_contract.yaml`）。
- KAN-ILT 输出 sigmoid 到 [0,1]；`config/lithosimple.txt`（KernelNum=24, TargetDensity=0.225, DoseMax=1.02）不可变。
