# Plan: 程序化回滚调度落地

**Source PRD**: `.claude/prds/rollback-dispatch-autonomous-loop.prd.md`
**Selected Milestone**: Milestone 1 — 回滚调度落地
**Complexity**: Medium

## Summary

为五类回滚触发源（decision_engine / preflight / runner / reviewer / watchdog）建立程序化统一入口 `RollbackDispatcher`：从 `active_run.json` 推断回滚源状态（消除测试 harness 的硬编码 `from_state`），自动串接 RollbackExecutor 撤销动作 + registry 记账 + 状态机收尾 + WorktreeManager 物理 teardown。同时修复 in-place 模式 REJECT/ROLLBACK 均还原配置的工作树残留问题。`decision_engine.evaluate` 保持纯函数不变，调度在判定之外（PRD out-of-scope）。watchdog 触发源的接线属 Milestone 2，本计划仅定义其接入点。

## Patterns to Mirror

| Category | Source | Pattern |
|---|---|---|
| Naming | `orchestration/rollback.py:19-20,68-80` | 常量 `VERDICT_ROLLED_BACK`/`VERDICT_ROLLBACK_FAILED`；`execute()` 返回 `{status, action, detail, experiment_id}` dict |
| Errors | `orchestration/rollback.py:86-88` | 缺必需参数 = 调用方 bug → `raise ValueError`；运行时 git 失败 → 返回 ROLLBACK_FAILED（显式暴露不吞） |
| Errors | `orchestration/state_manager.py:145-148` | 非法状态转换 fail-loud：`raise ValueError(f"非法转换: {from} -> {to}")` |
| Data access | `orchestration/state_manager.py:165-172` | `restore()` 读 active_run.json → `{state, previous_state, ...}`；`transition()` 写 |
| Data access | `orchestration/worktree.py:105-107,250-266` | `meta(exp_id)` 读 worktree 元数据；`rollback(exp_id)` 幂等物理 teardown（reset + remove + branch -D） |
| Data access | `orchestration/registry.py:97-111,227-233` | `append_event` 审计；`update_status` 记 ROLLED_BACK；`get_experiment` 查幂等 |
| Tests | `tests/test_rollback.py:21-37,82-98` | `git_repo` 临时 git 仓库 fixture；类分组（TestInplace/TestWorktree/TestBookkeeping）；真实 git 断言 |
| Tests | `tests/loop_harness.py:312-333` | `RoundDriver.run_one_round` 的 ROLLBACK 分支——改造为调用调度层（删除硬编码 from_state） |

## Files to Change

| File | Action | Why |
|---|---|---|
| `orchestration/rollback_dispatcher.py` | CREATE | 程序化回滚调度层（MVP 1）：统一入口 + from_state 推断（MVP 6）+ in-place REJECT/ROLLBACK 还原（MVP 4） |
| `tests/test_rollback_dispatcher.py` | CREATE | 调度层单元/集成测试（镜像 test_rollback.py 风格） |
| `tests/loop_harness.py` | UPDATE | ROLLBACK 分支改用调度层（替换手工 RollbackExecutor + 硬编码 from_state）；补 in-place REJECT 还原 |
| `skills/experiment/SKILL.md` | UPDATE | step 9/18：preflight FAILED 与 ROLLBACK/REJECT 收尾改走调度层 |
| `skills/reviewer/SKILL.md` | UPDATE | INVALID → 自动回滚指向调度层入口 |

## Tasks

### Task 1: 调度层核心 `RollbackDispatcher.dispatch_rollback()`
- **Action**: 新建 `orchestration/rollback_dispatcher.py`。`RollbackDispatcher(framework_root, domain_repo_root=None)` 默认解析 `Registry(root/registry)` / `StateManager(root/state)` / `WorktreeManager(root, domain_root)`。`dispatch_rollback(*, experiment_id, reason, source, changed_files=None, registry=None, state_manager=None, worktree_manager=None) -> dict`：
  1. 幂等守卫：`registry.get_experiment(exp_id)["status"] == "ROLLED_BACK"` → 返回 noop 报告（防双触发源并发回滚）
  2. `_resolve_from_state()`：从 `state_manager.restore()` 取 `state`，若在 ROLLBACK 合法源状态集（`_TRANSITIONS` 中 `"ROLLBACK" in tos` 的 8 个状态）则用之；否则回退 `previous_state`；均不可用 → `raise RuntimeError`（fail-loud）
  3. 模式判定：`worktree_manager.meta(exp_id)` 含 `worktree_path` + `parent_commit` → worktree；否则 inplace（inplace 必须显式传 `changed_files`，缺失 → `raise ValueError`，还原范围限定 changed_files）
  4. 调用 `RollbackExecutor.execute(...)`（携带推断 from_state + registry + state_manager）→ worktree 模式追加 `WorktreeManager.rollback(exp_id)` 物理 teardown（幂等）
  5. 返回 `{status, action, detail, experiment_id, mode, source, from_state}`
- **Mirror**: `rollback.py:86-88` 错误约定；`state_manager.py:26-47` ROLLBACK 可达状态集
- **Validate**: `python -m pytest tests/test_rollback_dispatcher.py -q`

### Task 2: in-place REJECT 还原（MVP 4）
- **Action**: `revert_inplace_reject(*, experiment_id, reason, changed_files, registry, state_manager, worktree_manager)`：仅 in-place 模式调用——`git checkout HEAD -- <changed_files>` 还原配置（复用 RollbackExecutor inplace 语义），**不做** ROLLBACK 状态转换（状态机继续 BACK_PATH → NEXT_LOOP）；worktree 模式 REJECT 维持 `WorktreeManager.rollback(exp_id)`（main 从未被触碰）。
- **Mirror**: `rollback.py:_revert_inplace`（52-57）；`loop_harness.py:334-340` 现有 REJECT 分支
- **Validate**: `python -m pytest tests/test_rollback_dispatcher.py::TestRejectInplace -q`

### Task 3: from_state 推断（MVP 6）
- **Action**: `_resolve_from_state()` 实现 + 单测：active_run `state` 合法 → 用之；非法 → 回退 `previous_state`；均非法 / 无 active_run → raise。断言推断结果满足 `state_manager.transition(from_state, "ROLLBACK")` 合法。覆盖 RUN_EVALUATION、POST_RUN_REVIEW（经 previous_state 回退）、以及无 active_run fail-loud 三态。
- **Mirror**: `state_manager.py:26-47`（_TRANSITIONS）、`:138-163`（transition 校验）
- **Validate**: `python -m pytest tests/test_rollback_dispatcher.py::TestFromStateInference -q`

### Task 4: 接线 loop_harness + 集成验证
- **Action**: `tests/loop_harness.py` ROLLBACK 分支（:312-333）改为 `RollbackDispatcher(...).dispatch_rollback(...)`，删除硬编码 `from_state="RUN_EVALUATION"`；补 in-place REJECT 还原调用（决策后 changed_files 恢复 baseline）。确认 `test_pipeline.py`（TestRollbackPipeline / TestWorktreePipeline）、`test_loop_rounds.py` 全绿。
- **Mirror**: `loop_harness.py` 现有分支结构（step 14/15）
- **Validate**: `python -m pytest tests/test_pipeline.py tests/test_loop_rounds.py -q`

### Task 5: skills 接线（decision_engine / preflight / reviewer 触发源）
- **Action**: `skills/experiment/SKILL.md` step 18 ROLLBACK/REJECT 收尾与 step 9 preflight FAILED 分支改引用调度层；`skills/reviewer/SKILL.md` INVALID → 调度层。在 SKILL 中声明五类触发源接入点表（watchdog 标注「Milestone 2 接线」，本计划定义接口即可）。
- **Mirror**: SKILL.md 现有回滚描述（experiment step 18, reviewer 决策原则）
- **Validate**: `python -m pytest tests/test_skills.py -q`（若存在 SKILL 一致性测试）

## Validation

```bash
cd d:\codesforOpenCode\model-optimize-loop
python -m pytest tests/test_rollback_dispatcher.py tests/test_rollback.py tests/test_pipeline.py -q
python -m pytest tests/ -q
python -m ruff check orchestration/ tests/
```

## Risks

| Risk | Likelihood | Mitigation |
|---|---|---|
| 调度层误判 from_state | 中 | active_run `state` + `previous_state` 回退；均非法 fail-loud（PRD 风险表既有缓解） |
| 双触发源并发回滚（reviewer + watchdog 同时判 ROLLBACK） | 低 | registry ROLLED_BACK 幂等守卫返回 noop |
| in-place REJECT 还原误伤未提交的手工改动 | 低 | 还原范围限定 `changed_files`（PRD: in-place 还原范围限定 changed_files） |
| 现有 loop 测试因接线改动回归 | 中 | loop_harness 改造后跑全量 `tests/` + ruff |

## Acceptance

- [ ] 新增 `orchestration/rollback_dispatcher.py`：`dispatch_rollback` 统一入口 + `revert_inplace_reject` + `_resolve_from_state`
- [ ] from_state 从 active_run.json 推断，非法时 fail-loud；生产代码与测试不再有硬编码 from_state 调用方
- [ ] in-place REJECT/ROLLBACK 后 changed_files 恢复 baseline，工作树无残留（测试断言）
- [ ] ROLLBACK 决策 → registry(ROLLED_BACK) + git(还原) + state(IDLE) 三方一致（集成测试断言）
- [ ] loop_harness 全部走调度层；`test_pipeline` / `test_loop_rounds` 全绿
- [ ] experiment / reviewer SKILL 接线到调度层；watchdog 接入点文档化留给 Milestone 2
- [ ] `decision_engine.evaluate` 签名与副作用未改动（保持纯函数）
