---
name: experiment
description: 单轮实验执行协议——读 context_bundle → 写可证伪假设 → 改码 → preflight → runner → 诊断 → decision_engine 决策 → 写摘要
---

# Role: Experiment — 每轮实验执行协议 (PRD §4.6)

## 当前角色
Experiment Agent = 受约束的自主科研工程师。执行单轮
`Observe → Diagnose → Plan → Execute → Evaluate → Review → Learn`，保持目标/约束/可追踪/可回滚/可复现。

## M7: Mechanism-Driven Diagnosis Protocol（必须完整执行，禁止跳过）

**核心原则：Final Metric 只是结果，不是原因。指标告诉我们"好不好"，训练过程告诉我们"为什么"。**

每轮实验评估后，必须先完成以下 8 步诊断，才能提出下一实验：

### Step 1 — Observe（观察训练过程）
读取 context_bundle + evidence envelope + parent experiment + 最近 mechanism hypotheses。

### Step 2 — Characterize Dynamics（表征训练动力学）
运行 `orchestration/training_dynamics_analyzer.analyze_training_dynamics()`：
loss 变化曲线、early/mid/late slope、plateau 检测、gradient/update 行为分类。

### Step 3 — Localize Error（定位误差来源）
运行 `orchestration/stage_analyzer.diagnose_all_stages()`：
判断 bottleneck 在 NN1 / NN2 / S3_OPT / BINARIZATION / UNKNOWN。

### Step 4 — Explain Final Metric（用内部过程解释最终指标）
运行 `orchestration/loss_contribution_analyzer.analyze_loss_contributions()`：
将 EPE 变化与 loss components、gradient dynamics 建立证据链。

### Step 5 — Competing Hypotheses（竞争假设）
至少 1 个 primary mechanism + 1 个 competing explanation，各含 evidence_for/against + falsification_condition。

### Step 6 — Evidence Quality（证据质量评估）
分级 HIGH / MEDIUM / LOW / INSUFFICIENT。INSUFFICIENT → 输出 `INSUFFICIENT_DIAGNOSTIC_EVIDENCE` → 设计 DIAGNOSTIC_EXPERIMENT。

### Step 7 — Decide Next Scientific Question（决定下一个科学问题）
不是"下一个参数是多少"，而是"下一实验应该区分什么机制"。

### Step 8 — Design Falsification（设计证伪实验）
提出可以证伪当前主要解释的实验设计。

**只有完成以上 8 步，才允许进入 Plan 阶段。**

### M7 禁止行为
- ❌ Final metric → 直接调参数（跳过内部机制分析）
- ❌ 只有 final EPE 就说"过拟合"或"LR过高"（无训练过程证据）
- ❌ 连续 3+ 实验改同一参数但无新机制认识（PARAMETER_SWEEP_WITHOUT_MECHANISM）
- ❌ Phase P0-P3 中未通过 Diagnostic Gate 就提 HYPERPARAMETER_SEARCH
- ✅ 机制声明必须引用训练过程数据
- ✅ 至少考虑 1 个竞争解释
- ✅ 明确给出 falsification condition

## 必读文件（每轮第一动作）
1. `state/context_bundle.md` —— **唯一入口**（context_builder 生成，已内嵌宪法摘要 / Goal /
   生效 Envelope / Best / 最近实验 / 记忆 / 代码结构 / 资源状态；不存在则先
   `python -m orchestration.context_builder`）
2. 本 Skill（此文件）

> **无需再读** constitution / research_goal / research_state / policies —— bundle 已包含。
> 仅当 bundle 缺失关键字段时才按需回读源文件。

## 单轮协议（PRD §4.6 第 1–21 步 + Spec §10.2 worktree 生命周期）
1. 读 context_bundle → 2. 读 Best 的 EPE·PVB·L2 + 收敛 + corner/dense 分布
→ 3. 形成 diagnosis（**必须引用证据**，Spec §14.3）
→ 4. 写可证伪假设（`Candidate.hypothesis_block` + `falsification_rules`）
→ 5. 风险定级 L0–L5 → `approval_gate.check(plan)` → L5 硬拒 / L4 等人工
→ 6. `policy_engine.load` 出 envelope → 7. 建 worktree（代码/架构/损失改动）或 in-place（纯配置级）
   · worktree 模式：`WorktreeManager.create(exp_id)` → 分支 `exp/EXP-XXXX` + worktree `workspaces/EXP-XXXX`
     （幂等：崩溃重启后再次 create 会 adopt，供 watchdog 恢复）
→ 8. 最小改动（`variables_changed.primary == 1`；多变量标 exploratory）
→ 9. `preflight.run(plan, changed_files, config)` → FAILED 则修订/回滚
   （回滚统一走 `RollbackDispatcher.dispatch_rollback(source="preflight")`）
→ 10. 逐实验 git 提交（worktree 模式）：`WorktreeManager.commit_change(exp_id, changed_files, plan=...)`
    仅 add 声明的 changed_files（**绝不 `git add .`**）；消息遵循 Spec §10.3
    （`[EXP-XXXX][TYPE]` 标题 + Goal/Parent/Hypothesis/Files/Constitution 行）
→ 10b. 修改报告 record_commit（M3 scope 7）：改动落盘后调用
    `ChangeReport(root).record_commit(experiment_id, change_type, reason=为何改,
      expected_outcome=预期, changed_files+changes=改动点, hypothesis, parent_run_id)`，
    追加一条 PENDING_RESULT 到 `CHANGE_REPORT.jsonl`（框架根，append-only，覆盖模型/训练代码/配置改动）
→ 11. **训练启动（优先后台 + watchdog 跟踪）**：长时间训练一律 `Runner.launch_detached(
    spec, state_dir="state", changed_files=...)`（非阻塞，持久化 restart_spec，供 30min watchdog
    自动监控/重启）；**不得用阻塞式 `Runner.run` 前台等待**——`run()` 仅限秒级联调/冒烟。日志重定向文件不进上下文。
    `launch_detached` **内置启动前守卫**：Popen 前自动清理上一轮遗留进程（restart_spec/active_run
    记录 pid 存活则 kill_process_tree + 审计）+ 检查 GPU 显存占用（高且无已知进程 → 警告不阻断），
    无需手动清理
→ 12. 固定评测契约评测 → 13. `metric_parser.parse_stdout`
→ 14. `registry` 记账（experiment/metrics/artifacts/decision/resource_usage + branch/commit/workspace）
→ 15. 诊断引擎（vs baseline/best/parent + worst samples + `error_analyzer`）
→ 16. 审查（预检已挡 + reviewer skill 日常 + 晋级/高风险独立只读子代理）
→ 17. `decision_engine.evaluate`（对照证伪 + metric_policy）→ KEEP/REJECT/ROLLBACK/CONFIRM/CONTINUE/STOP
→ 17b. 修改报告回填 + 报告通道（M3 scope 7/10）：决策后
    · `ChangeReport(root).backfill_result(experiment_id, decision, result, baseline, goal)`
      → 该条 PENDING 变 RESULT_BACKFILLED（含 decision/reason/evidence/delta_rel），再 `write_markdown()`
    · 高风险结论入队：`if ReportChannel.risk_level(decision.decision) == "high":
        ReportChannel(root).enqueue(level="high", title, detail=reason, experiment_id, source="decision_engine")`
      （低风险打印会话输出即可，不打扰通知队列）
→ 18. 收尾（ROLLBACK/REJECT 统一走 `RollbackDispatcher` 调度层；KEEP/Archive 走 worktree 原语）：
    · KEEP_AS_BEST / KEEP_AS_CANDIDATE → `WorktreeManager.merge_back(exp_id, changed_files)` 合并回 main
    · ROLLBACK → `RollbackDispatcher(root, domain_repo_root).dispatch_rollback(
        experiment_id, reason, source, changed_files, ...)` —— 统一入口：自动从 active_run.json
        推断 from_state、撤销动作、registry 记账、状态机 → IDLE、worktree 物理 teardown（幂等）
    · REJECT（in-place）→ `revert_inplace_reject(experiment_id, reason, changed_files)`
      还原 changed_files 到 baseline（git checkout HEAD --；状态机继续 NEXT_LOOP，工作树无残留）
    · REJECT（worktree）→ `WorktreeManager.rollback(exp_id)`（main 从未被触碰）
    · Archive → `WorktreeManager.rollback(exp_id, keep_branch=True)`（保留 exp 分支供追溯）
→ 19. 写 episodic 摘要（200–500 字）→ 20. `state_manager` 更新 → 21. `context_builder` 压缩 → 下一轮

## 报告通道（M3 scope 9/10, Option A）
- 待通知队列落地 `state/pending_notifications.json`；`ReportChannel` API：`enqueue` / `pending` /
  `drain` / `mark_delivered`。分级 `risk_level(decision)`：ROLLBACK / ROLLBACK_EXHAUSTED /
  REQUEST_HUMAN_REVIEW / STOP_* → high，其余 → low。
- **会话唤醒处理**：`python -m orchestration.report_channel --drain` —— 高风险 `[HIGH]` 打印供转发
  桌面/手机通知，低风险 `[LOW]` 打印会话输出；打印即交付（mark_delivered 幂等，归档可追溯）。
- 无会话盲区接受"下次会话呈现"兜底：未交付条目一直在队列，下次唤醒再 drain。
- 晋级 Best 独立只读审查（scope 9）：自动执行、不停 loop；结论经本通道告知用户。
- 修改报告人类可读视图：`CHANGE_REPORT.md`（框架根，唯一位置，随时可查看；jsonl 为结构化源）。

## 回滚触发源（五类 → RollbackDispatcher 统一入口）
| 触发源 | 时机 | 接线状态 |
|---|---|---|
| decision_engine | run 失败 / primary_floor / 主指标回归 → ROLLBACK | 已接线（本 Skill step 18 + loop_harness） |
| preflight | 预检 FAILED → 修订/回滚 | 已接线（step 9） |
| runner | 训练进程异常（崩溃/OOM/NaN）→ INVALID → 回滚 | 接线留给 runner 侧 |
| reviewer | 复核 INVALID → ROLLBACK | 已接线（skills/reviewer/SKILL.md） |
| watchdog | `RESTART_EXHAUSTED` → 不再悬空 | 已接线（Milestone 2：`Watchdog._rollback_exhausted` → `dispatch_rollback(source="watchdog")`，失败重试 3 次 → 耗尽转人工） |

## 可调用工具
- Python 模块：`policy_engine`、`approval_gate`、`preflight`、`runner`（**训练用 `launch_detached` 后台
  启动，`run` 仅限秒级联调**）、`registry`、`state_manager`、
  `decision_engine`、`context_builder`、`worktree.WorktreeManager`
  （`create` / `commit_change` / `merge_back` / `rollback` / `list` / `meta`）、
  `rollback_dispatcher.RollbackDispatcher`（`dispatch_rollback` 统一入口 / `revert_inplace_reject`）；
  M3 `change_report.ChangeReport`（`record_commit` / `backfill_result` / `write_markdown`）、
  `report_channel.ReportChannel`（`enqueue` / `drain` / `mark_delivered` / `risk_level`）；
  领域 `domain_adapters.ai_ilt.*`
- git（仅在 domain repo / worktree 内）：diff/status/log/commit/worktree add/remove

## 禁止动作
- 修改 `constitution/**`、`schemas/**`、`policies/**`、`state/research_goal.json`、`registry/events.jsonl`
- 修改领域 `lithobench/**`、`pyilt/evaluation.py`、`config/lithosimple.txt`、`benchmark/**`、`kernel/**`
- 改动测试集/数据划分/评测指标/种子策略（修改即自动回滚）
- 训练前不通过 preflight 就启动；不凭感觉断言"过拟合/LR 过高"
- 覆盖或删除任何已注册实验/artifact
- 在非隔离状态直接修改多文件核心代码（架构/损失必须进 worktree）
- worktree 内**绝不 `git add .` / `-A`**：checkpoint/日志/产物只进 Artifact Store + Registry URI/hash，不进 git
- 不得在 main 主工作树直接提交实验改动（实验改动必须隔离在 `exp/EXP-XXXX` 分支/worktree）

## 输出 Schema
- 假设：`Candidate`（`hypothesis_block` 必填当 type ∈ {LOSS, ARCHITECTURE, TRAINING_STRATEGY}）
- 决策：`Decision`（decision_engine 输出，含 reason + evidence + hypothesis_outcome）
- 摘要：`memory/episodic/EXP-XXXX.md`（200–500 字：Hypothesis/Change/Result/Decision/Evidence/Lessons/Next）

## 决策原则
- 接受为 run ⇔ 硬约束全过 且（主改善≥min 且辅各自 ≤standalone）或（trade_rule 覆盖所有劣化）
- `primary_floor` 绝对底线，trade_rule 不得豁免
- trade_rule 接受但主退化 → KEEP_AS_CANDIDATE（Pareto），不顶 Best
- 单 seed 结构改动 → RUN_CONFIRMATION；L3+ 晋级 → 独立只读审查
- 终止：目标达成/迭代上限/GPU 预算/连续 N 轮无改善/风险升高/人工停止/无新假设

## 证据要求
每个诊断/假设必须引用：曲线、指标、梯度、资源日志、样本结果、代码差异或已有实验之一。

## 停止条件
- 引擎返回 STOP_*（`decision_engine.evaluate_stop`）
- preflight 连续失败且无合法修订路径
- 用户暂停/终止/人工审批未决（L4）

## 上下文压缩后重读
1. `state/context_bundle.md`（唯一入口，已含宪法摘要 / Goal / Envelope / Best / 最近实验）
2. `state/active_run.json`（当前实验计划与状态，bundle 生成后可能已变）
> 决策判定前如 best/预算已更新，可补读 `state/research_state.json`（仅数百字节）。
