# 程序化回滚调度 + 自主循环加固 (Rollback Dispatch & Autonomous Loop Hardening)

## Problem

model-optimize-loop 框架中，回滚触发源（decision_engine / preflight / runner / reviewer / watchdog）只产出决策数据，真正调用 `RollbackExecutor` 的动作只存在于测试 harness 与 agent 的 SKILL 指令里。实验失败或主指标恶化后，代码/配置可能残留污染工作树——registry 显示 ROLLBACK 但 git 状态未还原；同时每次模型/训练代码与配置改动无追溯记录（为何改、预期什么、改了哪），证伪/恶化实验的负面知识也不进经验文件。对长时自主循环而言，污染的代码会带偏后续每一轮的比较基线，不可接受。

## Evidence

- `RollbackExecutor.execute` 在 orchestration 生产代码中零调用方（codegraph callers 为空；grep 确认仅 `tests/` 与 `skills/*/SKILL.md` 引用）。
- watchdog（`orchestration/watchdog.py`）无任何 rollback 引用：`RESTART_EXHAUSTED` 后实验状态悬空于 RUNNING/CRASHED，git 改动不回滚。
- in-place 模式 REJECT/ROLLBACK 无还原路径：`tests/loop_harness.py` 的 worktree 收尾分支仅在 worktree 模式下执行。
- `decision_engine.evaluate` 的证伪分支先于主指标回归分支返回 REJECT，短路 ROLLBACK（`decision_engine.py:324-343`）。
- `learn()` 对 REJECT/ROLLBACK 一律不记录（`learn.py:89`），证伪/恶化知识不进入 `match_experience` 检索。
- 状态机 `from_state` 由调用方硬编码（`tests/loop_harness.py:319`），执行器不读当前真实状态。

## Users

- **Primary**: Leon（框架唯一操作者）；Claude Code 为唯一执行窗口，agent 是执行者。触发需求：启动长时自主循环，离场期间框架自行推进实验，且保证可回滚、可追溯、关键结论可送达。
- **Not for**: 无外部多用户场景；不涉及多人协作审批流。

## Hypothesis

We believe **加入程序化回滚调度层与硬性状态保证** will **消除"实验失败/恶化后代码未回滚"的污染，并让循环全程自主执行且修改可追溯** for **model-optimize-loop 的操作者**。
We'll know we're right when **每一轮失败/恶化实验自动到达 registry(ROLLED_BACK) + git(工作树干净) + 状态机(IDLE) 三方一致**，且 **每次代码与配置改动自动生成含原因/预期/改动点的报告条目、明显恶化的实验可通过 `match_experience` 检索到**。

## Success Metrics

| Metric | Target | How measured |
|---|---|---|
| 回滚一致性 | 100% ROLLBACK 决策 → 三方一致 | 集成测试断言 registry/git/state 终态 |
| 回滚失败兜底 | 0 个未处理（重试 N 次后转人工） | 待通知队列 / 审计事件无孤儿 ROLLBACK_FAILED |
| 修改报告覆盖 | 100% 代码与配置改动有条目 | 测试断言每次提交/决策对应一条报告行 |
| 经验文件覆盖 | 明显恶化实验 100% 可检索 | `learn()` 测试 + `match_experience` 命中 |

## Scope

**MVP**

1. **程序化回滚调度层**：五类触发源（decision_engine / preflight / runner / reviewer / watchdog）统一入口，自动串接撤销动作 + registry 记账 + 状态机收尾
2. **回滚失败自动重试 N 次**（默认 3），仍失败 → 暂停 loop 转人工
3. **watchdog `RESTART_EXHAUSTED` 触发回滚**，不再悬空
4. **in-place 模式 REJECT/ROLLBACK 均还原配置**，工作树不再残留
5. **决策修正**：证伪 + 主指标明显恶化 → `ROLLBACK`（不再被 REJECT 短路）；明显恶化的实验写入经验文件（`learn()` 放行）
6. **回滚当前状态由调度层从 `active_run.json` 推断**，消除调用方硬编码
7. **修改报告程序化生成**：commit/决策时刻自动组装（原因/预期结果/改动点）+ 结果回填；覆盖模型/训练代码与配置改动；循环中累计、追加式
8. **CLAUDE.md 自动化与报告规则**：跑起来后代码修改免人工确认；报告文档位置唯一、可随时查看
9. **晋级 Best 独立只读审查**：自动执行、不停 loop；结论经报告通道告知用户
10. **报告通道（Option A）**：待通知队列 + agent 会话唤醒时处理——高风险结论推桌面/手机通知，低风险打印会话输出；接受无会话盲区（下次会话呈现兜底）

**Out of scope**

- 移除 `approval_gate` / watchdog 重启风暴人工闸门 — **保留**
- 改造 `decision_engine` 为非纯函数 — 保持无副作用，调度在判定之外
- 引入 Python 侧推送基建（winotify / webhook） — 会话关闭盲区用"下次会话呈现"兜底
- 修改 agent-driven 框架哲学（执行窗口仍是 Claude Code，只是接线变程序化）

## Delivery Milestones

<!-- Business outcomes, not engineering tasks. /plan turns each into a plan. -->
<!-- Status: pending | in-progress | complete -->

| # | Milestone | Outcome | Status | Plan |
|---|---|---|---|---|
| 1 | 回滚调度落地 | 五类触发源全部自动回滚，registry/git/state 三方一致 | in-progress | [.claude/plans/rollback-dispatch-autonomous-loop.plan.md](plans/rollback-dispatch-autonomous-loop.plan.md) |
| 2 | 失败兜底加固 | 回滚重试 N 次 + 转人工闭环；watchdog 悬空消除 | pending | — |
| 3 | 修改报告 + 报告通道上线 | 每次改动可追溯，高风险结论送达用户 | pending | — |
| 4 | 知识沉淀修复 | 明显恶化实验进入 `match_experience` 检索 | pending | — |

## Open Questions

- [ ] 回滚重试 N 的取值（默认 3，可调）
- [ ] 报告文档文件名/位置（默认框架根 `CHANGE_REPORT.md`）
- [ ] "明显恶化"沿用现有 `min_improvement` 阈值，还是新增独立阈值
- [ ] `learn()` 记录明显恶化时 `outcome` 字段形态（沿用 `negative` 还是新增 `rolled_back`）

## Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| 调度层误判状态机 `from_state` | 中 | 审计记录错、异常中断 | 从 `active_run.json` 推断 + 非法转换 fail-loud |
| 全自动回滚误伤良性改动 | 低 | 工作成果丢失 | 仅对触发源命中的实验执行；ROLLBACK 与 REJECT 语义区分、in-place 还原范围限定 `changed_files` |
| 经验文件膨胀 | 中 | 检索噪音 | 仅明显恶化/受控确认入文件，条目压缩 |
| 无会话时高优先级事件延迟告知 | 高（已接受） | 用户延迟知晓 | 下次会话呈现 + 报告文档随时可查 |

---
*Status: DRAFT — requirements only. Implementation planning pending via /plan.*
