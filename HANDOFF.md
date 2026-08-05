# HANDOFF — Loop 模拟验证实验（设计已批准，执行待启）

> 会话交接文件。本会话已完成 brainstorming → 设计文档 → 实现计划，**尚未开始执行**。
> 下个会话从本文件 + 计划文件直接进入执行。

## 1. 任务概述

验证 loop 编排链是否符合预期：**所有训练环节不真实执行**（假训练脚本模拟其 stdout 输出），逐环节断言下一环节正确执行，直到 **loop 完成第 2 轮并成功启动第 3 轮 `LOAD_CONTEXT`**。

交付形态：**pytest 集成测试**（用户已定案）。训练全部由假脚本模拟，`metric_parser` 之后全真实执行。

## 2. 当前状态（截至本会话结束）

| 项 | 状态 |
|---|---|
| 设计 | ✅ 已批准（含「零副作用」要求） |
| Spec | ✅ `docs/superpowers/specs/2026-08-05-loop-simulation-verification-design.md`（commit `115fbf3`） |
| Plan | ✅ `docs/superpowers/plans/2026-08-05-loop-simulation-verification.md`（commit `a6264e6`） |
| 基线测试 | ✅ 现有 168 个测试全绿 |
| 执行 | ⏳ **未开始**，执行方式尚未选择 |

## 3. 已定案的 5 项设计决策

| 决策点 | 定案 | 理由 |
|---|---|---|
| 交付形态 | pytest 集成测试 | 最符合「测试下一环节是否正确执行」，可重复跑、可进 CI |
| 模拟手段 | 假训练脚本（真实 subprocess 打印标准评测行） | 完整走通 Runner→parse_stdout 边界，恰好验证「训练后下一环节=metric_parser」 |
| 覆盖深度 | 主用例（2×KEEP_AS_BEST+第 3 轮循环）+ 路径矩阵（REJECT/ROLLBACK/STOP） | 「验证所有流程」的粒度 |
| 驱动位置 | 测试侧 RoundDriver（`tests/loop_harness.py`），不改生产代码 | agent 推理步骤由测试提供 plan 作替身 |
| 状态推进缺口 | 补生产缺口 `StateManager.apply_decision()` | 否则第 2 轮 bundle 的 Best 恒为「无」、预算计数恒为 0，循环未真正前进 |

## 4. 关键发现（设计依据）

**协议第 18 步 UPDATE_STATE 在生产代码里没有实现。**
`best_run` / `iterations_used` / `no_improvement_rounds` / `current_experiment_id` 全量 grep 确认：**只被读**（context_builder 渲染 bundle、decision_engine.evaluate_stop 作入参），**无任何生产模块写回 research_state.json**。现有 test_pipeline.py 决策后也只推进 active_run.json。→ 本实验作为 RED 暴露缺口，交付物含最小生产补充 `apply_decision()`。

## 5. 已提交产物（仅 2 个 commit，与本会话之前的脏工作树无关）

```
115fbf3  docs: add loop simulation verification experiment design
a6264e6  docs: add loop simulation verification implementation plan
```

⚠️ 会话启动时工作树已有未提交改动（CLAUDE.md、PRD.md、README.md、orchestration/*.py、tests/*、policies/* 等 + 未跟踪 watchdog.py/scripts/）——**与本次任务无关，勿动**。

## 6. 下一步：执行计划（7 个 TDD 任务）

完整任务定义见 `docs/superpowers/plans/2026-08-05-loop-simulation-verification.md`。摘要：

| # | 任务 | 交付文件 | 要点 |
|---|---|---|---|
| 1 | `apply_decision` 单测 RED→GREEN | 改 `orchestration/state_manager.py` + `tests/test_state_manager.py` | **唯一生产改动**；iterations 每轮 +1（成败都算）、no_improvement KEEP 归零否则 +1、best_run 仅 KEEP 更新、goal 不匹配抛 ValueError |
| 2 | RoundDriver + 假脚本 + 快照 fixture | 新建 `tests/loop_harness.py` + `tests/test_loop_rounds.py`（冒烟） | `make_goal()` / `write_fake_train()` / `RoundDriver.run_one_round()` / `assert_framework_untouched`；假脚本从 command_args 读 EPE/L2/PVB |
| 3 | 主用例 | `tests/test_loop_rounds.py` | 2×KEEP_AS_BEST → best 逐轮更新、iterations=2、第 3 轮 LOAD_CONTEXT、events 含 2 条 runner |
| 4 | REJECT 路径 | 同上 | round2 EPE 9.9（rel −1%）→ REJECT、no_improvement=1、best 保持 round1、第 3 轮仍启动 |
| 5 | ROLLBACK 路径 | 同上 | round2 EPE 11.0（rel −12%）→ ROLLBACK、git checkout 撤销、state→IDLE、learn 不记录、IDLE 可重启 |
| 6 | STOP 路径 | 同上 | `make_goal(max_iterations=2)`、round2 后 STOP_BUDGET_EXHAUSTED、无第 3 轮 |
| 7 | 全量回归 + 零副作用确认 | 验证 | `pytest tests/` 全绿 + `git status --porcelain state/ registry/ memory/ logs/` 无输出 |

**执行方式尚未选择**（下个会话先向用户确认）：
1. Subagent-Driven（推荐）：每任务派发独立 subagent + 任务间审查
2. Inline：当前会话按 executing-plans 批量执行

## 7. 约束红线（必须遵守）

- **唯一生产改动** = `orchestration/state_manager.py` 的 `apply_decision`；其余全部在 `tests/`。
- **禁止修改**：`constitution/**`、`schemas/**`、`policies/**`、`state/research_goal.json`、`registry/events.jsonl`（真实框架）。
- **零副作用**：所有写入显式钉死 `tmp_framework`/`tmp_domain`（Registry/StateManager/ContextBuilder/learn/Runner/RollbackExecutor 全部传临时路径）；`assert_framework_untouched` 快照真实框架 `state/ registry/ memory/ logs/`，逐字节断言不变。
- **指标契约**：假脚本必须打印 LithoBench 标准行 `[Initialized]: L2 <int>; PVBand <int>; EPE <float>; Runtime: 0.42s; Shots: 10`，否则 parse_stdout 返回 None → INVALID。
- **指标参数**：EPE minimize、min_improvement=0.02、goal baseline {EPE:10.4, L2:42364, PVB:44715}；两轮固定 HYPERPARAMETER_SEARCH（L1，不触发 RUN_CONFIRMATION）。

## 8. 恢复上下文最小文件集（按序读）

1. 本文件 `HANDOFF.md`
2. `docs/superpowers/plans/2026-08-05-loop-simulation-verification.md`（实现计划，7 任务）
3. `docs/superpowers/specs/2026-08-05-loop-simulation-verification-design.md`（规格，若计划细节不够）
4. `orchestration/state_manager.py`（待改）+ `tests/test_state_manager.py`（待追加）
5. `tests/conftest.py`（tmp_framework/tmp_domain fixture 来源）
6. `tests/test_pipeline.py`（既有单轮接线模式参考）
7. `orchestration/rollback.py`（RollbackExecutor 自管状态机→IDLE，勿重复 transition）
8. 项目 CLAUDE.md 的「启动时必须读取」清单（若进入正式 loop 操作）

## 9. 已知坑（实现时注意）

- `RollbackExecutor.execute()` **自己完成** `from_state→ROLLBACK→IDLE` 状态机收尾 + registry 记账（decided_by=rollback_executor）——harness 里不要再手动 `transition("ROLLBACK","IDLE")`。
- ROLLBACK 用例：`changed_files` 只含 `dev/KAUNetILT.py`；`dev/train_fake.py` 保持 untracked（写于 git commit 之后），不参与回滚。
- 状态机跨轮：round 2 必须从 `NEXT_LOOP→LOAD_CONTEXT` 起步（harness `_enter_run_training` 已处理 IDLE 与 NEXT_LOOP 两个入口）；STOP 后停在 RUN_EVALUATION（非 NEXT_LOOP），再启动会 AssertionError。
- bundle 最近实验按 `created_at` 排序（均 None → 顺序不定），断言用「包含」而非「顺序」。
- events.jsonl 每轮 1 条 `"role": "runner"` 事件（Runner.audit）；2 轮 = 2 条。
