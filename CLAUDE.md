# CLAUDE.md — model-optimize-loop 入口索引

> 本文件是唯一入口索引，不承载全部规则。完整规范见 `PRD.md`、`constitution/constitution.md` 与
> `Loop_Engineering_Specification_v1.0.md`。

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
| `state/restart_spec.json` | watchdog 重启 spec（训练启动时由 `Runner.launch_detached` 写入，运行时生成） |
| `state/watchdog_state.json` | watchdog 日志推进基线（hang 检测，运行时生成） |
| `registry/experiments.db` | 全部历史实验/指标/决策（SQLite） |
| `registry/events.jsonl` | 追加式审计日志 |
| `CHANGE_REPORT.jsonl` | 修改报告结构化源（append-only；每轮改动一条，决策后回填结果） |
| `CHANGE_REPORT.md` | 修改报告人类可读视图（**唯一位置、随时可查看**；从 jsonl 渲染） |
| `state/pending_notifications.json` | 报告通道待通知队列（会话唤醒 drain；高风险推通知，低风险打印） |

## 禁止直接修改的目录

- `constitution/**`、`schemas/**`、`policies/**`、`state/research_goal.json`、`registry/events.jsonl`
- 领域仓库内的 `benchmark/**`、`kernel/**`、`config/lithosimple.txt`、`lithobench/**`、`dataset/**`、
  `thirdparty/adaptive-boxes/**`、已有 checkpoint/`saved/**`（见 `constitution/immutable_paths.yaml`）

## Phase System（M4 — 两级状态机）

本 Loop 已升级为**两级状态机**：

**Level 1: Global Research Phase (state/research_plan.yaml)**
```
P0 Diagnosis → P1 Architecture → P2 Training → P3 Loss → P4 HPO → P5 Verification
```
- 阶段切换通过 `orchestration.phase_manager.PhaseManager` 确定性执行
- 每个阶段只允许特定实验类型（preflight 硬拦截违规类型）
- 支持有证据的 Phase Reopen（禁止无证据跳阶段）
- Exit Gate 满足后才能 advance

**Level 2: Local Experiment Loop（每轮 19 步）**
```
Observe → Diagnose → Plan → Execute → Evaluate → Review → Learn
```

**Phase 权限（P1 Architecture 示例）：**
- 允许：ARCHITECTURE_CHANGE, ABLATION, CONFIRMATION_RUN
- 禁止：HYPERPARAMETER_SEARCH, LOSS_CHANGE, TRAINING_STRATEGY_CHANGE
- Supporting Calibration：最多 6 次，仅 stage3.lr ∈ {1e-4, 2e-4, 3e-4}

**新增模块：**
- `orchestration/phase_manager.py` — 阶段状态机
- `orchestration/search_table.py` — 结构化实验特征表
- `orchestration/hpo_adapter.py` — 可插拔 HPO backend

**Context 过滤：** Experiment Agent 只能看到当前阶段信息，未来阶段目标被 context_builder 确定性过滤。

**Multi-seed 确认：** BestRunV2 区分 single_observation / confirmed / final。paired_seed_comparison 替代独立均值比较。

**负面经验记录：** REJECT 实验现在也被 learn.py 记录（outcome=negative），防止重试失败方向。

## 当前可用 Skills

## 任何实验开始前必须调用

- `python -m orchestration.preflight --plan <plan.json>`（或经 Experiment Skill 调用）
- Constitution manifest 校验：`python -m orchestration.preflight --check-manifest`

## 修改报告 + 报告通道（M3，PRD scope 7–10）

- **修改报告程序化生成**：每轮代码/配置改动在落盘后自动追加 `CHANGE_REPORT.jsonl` 一条
  （为何改 / 预期结果 / 改动点），决策后自动回填结果（decision/reason/evidence/delta_rel）。
  覆盖模型/训练代码与配置改动；循环中累计、追加式，不覆盖历史。人类可读视图 `CHANGE_REPORT.md`
  为**唯一报告位置**，随时可查看（每次回填后自动重渲染）。
- **报告通道（Option A）**：高风险结论入 `state/pending_notifications.json` 待通知队列；
  agent 会话唤醒时 `python -m orchestration.report_channel --drain` 处理——高风险 `[HIGH]`
  打印供转发桌面/手机通知，低风险 `[LOW]` 打印会话输出；打印即交付。无会话盲区接受
  "下次会话呈现"兜底（未交付条目一直在队列）。分级：ROLLBACK / ROLLBACK_EXHAUSTED /
  REQUEST_HUMAN_REVIEW / STOP_* → high，其余 → low。
- **自动化规则**：loop 跑起来后，允许目录内的代码/配置修改免人工确认（approval_gate 已按
  risk_level 分级自动放行 L0–L2）；L3+ 晋级自动派发独立只读审查（不停 loop），结论经报告通道告知。
- **禁止**：直接改写 `CHANGE_REPORT.jsonl` / `pending_notifications.json`（程序化追加；交付/回填
  走对应模块 API）。

## 心跳 Watchdog（30min 自动监控 + 异常重启）

> **训练启动规则（2026-08-08 定案）：长时间训练进程一律优先走 `Runner.launch_detached`（后台 + 持久化
> restart_spec + watchdog 定时跟踪），**不得**使用阻塞式 `Runner.run` 前台等待**。`run()` 仅限秒级联调/冒烟。

低预算独立守护：由系统调度器每 30 分钟触发一次，读 `state/restart_spec.json` 检查训练进程健康，
异常（崩溃/OOM/NaN/hang/日志停滞）时定位原因并自动重启，全程记 `registry/events.jsonl` 审计。

- 启动训练（会持久化重启 spec）：
  `Runner.launch_detached(spec, state_dir="state")`（非阻塞，返回 pid）

### 启动前守卫（2026-08-08 定案）

每次 `launch_detached` 在 Popen 之前自动执行 `launch_guard.pre_launch_guard`，防止 GPU 进程越积越多：

- **清理遗留进程**：读 `state/restart_spec.json` + `state/active_run.json` 的 pid（合并去重），
  若仍存活 → `kill_process_tree` + registry 审计（`role="launch_guard"`）；kill 失败 → `CLEANUP_FAILED`
  警告（不阻断启动）。之后 `record_launch` 把 restart_spec 覆盖为新 pid，watchdog 跟踪新 run。
- **GPU 显存检查**：`nvidia-smi memory.used` > 6144MB 且无已知活进程可清 → `GPU_WARN` 警告（不阻断）。
- 裸启动（无 `state_dir`）或 `guard=False` 时天然跳过守卫。
- 手动检查一次（dry-run 不杀进程不重启）：`python -m orchestration.watchdog --dry-run`
- 注册每 30 分钟调度（Windows）：`powershell -ExecutionPolicy Bypass -File scripts/install_watchdog_schedule.ps1`
  （默认 `IntervalMinutes=30`；等价 `schtasks /SC MINUTE /MO 30` / cron `*/30 * * * *`）
- 重启风暴守卫：同一 run 24h 内重启 ≥3 次 → `RESTART_EXHAUSTED` 停止自动重启、转人工
- ⚠️ Windows 存活探测必须走 `tasklist`，**不可用 `os.kill(pid, 0)`**（0==CTRL_C_EVENT 会误杀子进程）

## 任何上下文压缩后必须重新读取的最小文件集

1. `state/context_bundle.md`（唯一入口：已内嵌宪法摘要 / Goal / 生效 Envelope / Best / 最近实验）
2. `state/active_run.json`（当前实验计划与状态，bundle 生成后可能已变）

> 决策判定前如 best/预算已更新，可补读 `state/research_state.json`（仅数百字节）。
> 首次进入新会话且无 bundle 时，按「启动时必须读取的文件」执行。

## 关键约定（来自领域 CLAUDE.md，metric_parser/决策必须遵守）

- **L2/PVB 计算必须 LithoBench 标准**：0.5 二值化 ×255 + `torch.norm(p=2)`；评测 pipeline 见
  `lithobench/evaluate.py::evalRaw`。不得用裸 `F.mse_loss` 或未缩放 norm 比较。
- **评测契约 hash 变化 → 实验自动 INVALID**（`constitution/evaluation_contract.yaml`）。
- KAN-ILT 输出 sigmoid 到 [0,1]；`config/lithosimple.txt`（KernelNum=24, TargetDensity=0.225, DoseMax=1.02）不可变。
