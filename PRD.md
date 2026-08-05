# PRD: Loop Engineering for AI Research — model-optimize-loop

**文档类型：** Implementation PRD（可执行的实现规范）
**版本：** v0.1
**状态：** ready-for-agent（本仓库第一个文件，新会话按此实现）
**依据：** `D:\codesforOpenCode\codes\Loop_Engineering_Specification_v1.0.md`（以下简称 Spec）
**首个场景：** AI-ILT（AI-based Inverse Lithography Technology），在 `codes/lithobench-main` 上持续调优 ILT 模型
**技术栈：** Python 3.10+（pydantic / pyyaml / sqlite3 标准库 / pytest），Claude Code 作为唯一执行窗口

---

## 0. 决策日志（grill-me 会话结论，全部已定案）

| # | 决策点 | 结论 |
|---|---|---|
| Q1 | 调用形式 | **A**：Claude Code 窗口 = 每轮循环的推理执行器；Python orchestration = 确定性守卫层（状态机/策略/记账/预检/哈希校验）。单一执行窗口，角色用 Skill 切换 |
| Q2 | 仓库落点 | **C**：框架仓库 `D:\codesforOpenCode\model-optimize-loop\`。Cobus fork（`loop-engineering`）保留原位仅作参考 |
| Q3 | 领域关系/隔离 | **A**：框架纯框架；`codes/lithobench-main` 领域仓库 `git init` + baseline；两级隔离（配置/单文件级 in-place，代码级 worktree） |
| Q4 | 假设驱动 | **A + 交换率**：L2+ 推理型实验必填可证伪假设块，L1 超参扫描可降级；决策对照 falsification；最小变量约束；附加"容忍比率/交换率"权衡机制 |
| Q5 | 执行机制 | **C**：受控 Python Runner（subprocess）+ 审计；MCP servers 后置到 Demo 阶段；local + ssh 双后端 |
| Q6 | 远程拓扑 | **A**：本地为代码源头（git push 同步），远程为执行农场（scp 回传结果）；远程已就绪（lithobench-main + MetalSet + torch/CUDA）；SSH 凭据后补；前期测试本地跑 |
| Q7 | Registry | **A**：SQLite 五表 + events.jsonl 审计 + results.tsv 导出 + research_state.json 当前状态 |
| Q8 | 审查 | **C**：确定性守卫（Python）+ 日常同窗口 reviewer skill + 晋级/高风险独立只读子代理 |
| Q9 | Policy Engine | **A**：分层 YAML + `policy_engine.py` 合并 + `approval_gate.py`，输出 permission envelope |
| Q10 | 记忆/Context Builder | **A**：四层文件化 + `context_builder.py` → `context_bundle.md`；v1 不引 loop-context |
| Q11 | Policy Engine 层数 | **C**：8 层 → 3 层（Constitution>Domain>Experiment）。`competition_rules`/`agent_suggestion` 空壳删除（无 loader/无数据）；`global` 与 constitution 逐字重复 → 并入宪法层（仅留 tool_permissions）；`goal` 仅传停止条件；`human_override` 并入宪法层（运行时修订）；`experiment` 层激活 = 运行时 `plan.changed_files` 注入。若未来参加外部比赛，恢复 `policies/competition.yaml` + `_load_competition()`（~10 行） |

---

## 1. Problem Statement

研究人员在 ILT 模型调优中重复执行"改配置→改代码→跑训练→看日志→改评测→手工记结果→凭经验决定下一步"，存在五类问题（Spec §1.2）：

1. **人工操作密集**：配置修改、命令运行、日志检查、结果整理重复低创造。
2. **科研决策依赖个人经验**："下一轮改什么"不可编码、不可复用、不可传递。
3. **长期上下文易丢失**：多轮迭代中遗忘冻结模块、主指标、最佳版本、已失败方案、上轮决策原因。
4. **科研规范难保证**：Agent 可能无意改变测试集/评测/种子/预处理，产生"性能提升"但失去可比性。
5. **实验知识无法累积**：提交记录与聊天记录无法形成可检索、可复现、可学习的科研记忆。

本 PRD 交付一个 **Loop Engineering 框架**（`model-optimize-loop`），使 AI 在明确目标、科研约束和资源预算下，持续执行 `Observe → Diagnose → Plan → Execute → Evaluate → Review → Learn`，同时保持目标一致性、约束一致性、实验可追踪性、代码可回滚性、结果可复现性、知识可累积性（Spec §2.1）。

首个验证场景：在固定 Benchmark（MetalSet）、固定评测指标（EPE 主指标，L2/PVB 次指标）和资源预算下，自动优化现有 ILT Baseline，并保留完整实验记录（Spec §29）。

---

## 2. Solution（用户视角）

新会话在 `model-optimize-loop` 目录中启动 Claude Code，输入"开始一个研究循环"。系统会：

1. **主动提问**（kickoff intake）：一次一个问题，带默认值，请使用者补全所有 loop 需要的信息（目标、主/次指标、交换率、预算、Baseline、冻结范围、审批模式、执行后端等）。
2. 把信息固化成 `state/research_goal.json` + `state/research_state.json`。
3. 每轮自动完成：读上下文包 → 分析证据 → 形成假设 → 评估风险 → 修改代码/配置 → 预检 → 训练 → 评测 → 记账 → 诊断 → 审查 → 决策（保留/拒绝/回滚/确认/继续/停止）→ 写记忆 → 压缩上下文 → 下一轮。
4. 全程由 Python 层强制执行 Constitution（不可变路径/符号/评测契约）、策略（指标交换率、L0–L5 审批、预算停止）和审查（哈希/差异/有效性）。
5. 产出：可检索的 SQLite 实验档案、Markdown 实验报告、情景记忆摘要、Best Run 演化与 Pareto front，以及"谁/何时/为何改了哪些文件"的审计日志。

成功标准（Spec §2.4）：连续 ≥5 轮自动闭环；冻结文件被修改时训练前自动拒绝；任意失败实验可恢复；任一保留实验具备完整 config/commit/环境/seed/结果；上下文压缩后不遗忘关键约束。

---

## 3. User Stories

### 启动与目标
1. 作为研究员，我希望用一条命令启动一个研究循环，以便系统自动接管后续多轮迭代。
2. 作为研究员，我希望在启动时被逐一询问并补全目标、指标、预算、Baseline 等信息，以便系统无需猜测我的科研意图。
3. 作为研究员，我希望每个问题都带默认值，以便我可以快速回车接受而非逐项手填。
4. 作为研究员，我希望目标被持久化为 `research_goal.json` 并通过 schema 校验，以便下一轮/新会话可复用。
5. 作为研究员，我希望看到当前 Goal、Best Run、预算消耗、最近决策等状态概览，以便了解循环进度。
6. 作为研究员，我希望能够随时暂停、终止、修改目标、调整优先级、将某方向加入黑名单，以便保持对科研方向的主导权。

### 假设驱动与决策
7. 作为研究员，我希望每个推理型实验（Loss/架构/训练策略改动）都必须携带观察→诊断→假设→改动→期望→证伪条件，以便决策有据可依。
8. 作为研究员，我希望纯超参扫描可以省略完整假设块，以便网格搜索不被形式主义拖慢。
9. 作为研究员，我希望决策引擎对照证伪条件判断假设被证实/证伪，以便"保留"或"拒绝"是基于证据而非感觉。
10. 作为研究员，我希望可配置主/次指标的"交换率"（如主指标改善 5% 可接受辅指标劣化 10%；辅指标改善 10% 可接受主指标劣化 1%），以便进行 Pareto 权衡。
11. 作为研究员，我希望主指标有绝对底线（primary_floor），超出底线任何交换率都不得豁免，以便防止发散。
12. 作为研究员，我希望单 seed 的结构改动即使指标改善也自动追加确认实验，以便不把偶然改善当真实结果。
13. 作为研究员，我希望每轮尽量只验证一个主要变量，多变量改动被标记为探索性且不得用于消融结论，以便归因清晰。

### 隔离与回滚
14. 作为研究员，我希望配置级/单文件脚本级调优可以在现场 in-place 运行，以便最频繁的调优动作不被 worktree 开销拖慢。
15. 作为研究员，我希望多文件代码级改动（架构/损失）在独立 worktree 中进行，以便失败或否决后主仓库无损。
16. 作为研究员，我希望任意失败实验都能回滚到上一稳定提交，以便不污染 Best Run 与主分支。
17. 作为研究员，我希望大 checkpoint 不进 git，而是进 artifact 归档并以哈希+URI 记录，以便仓库保持轻量且可复现。

### 评测与可信度
18. 作为研究员，我希望测试集、评测指标、数据划分、种子策略默认不可修改，以便结果具备可比性。
19. 作为研究员，我希望修改冻结路径/受保护符号时系统在训练前自动拒绝，以便科研规范是强制的而非提示性的。
20. 作为研究员，我希望每次评测都记录 commit/config/数据集/evaluator/seed/环境哈希，以便缺失任一字段的结果不得进入 Best Run。
21. 作为研究员，我希望审查分层执行：确定性守卫挡常规违规、同窗口 skill 做日常复核、独立只读子代理只审查晋级/高风险决策，以便兼顾可信度与成本。
22. 作为研究员，我希望诊断必须引用证据（曲线/指标/梯度/资源日志/样本结果），以便避免"过拟合""LR 过高"这类无证据断言。

### 记忆与上下文
23. 作为研究员，我希望每轮只加载最小上下文（宪法摘要+Goal+Best+最近 3–5 实验+相关记忆+代码结构+资源），以便上下文不膨胀。
24. 作为研究员，我希望每个实验被压成 200–500 字情景摘要（Hypothesis/Change/Result/Decision/Evidence/Lessons/Next），以便跨会话检索。
25. 作为研究员，我希望上下文压缩后 Claude Code 重新加载最小文件集，以便不遗忘冻结范围/目标/Best/失败黑名单。
26. 作为研究员，我希望训练日志重定向到文件、不进上下文，以便长训练不撑爆窗口。

### 审计与协作
27. 作为审计者，我希望可回答"谁/什么 Agent 在何时基于什么原因改了哪些文件"，以便追溯。
28. 作为团队成员，我希望每个实验有标准 Markdown 报告 + 可复现命令，以便复现与交接。
29. 作为评委/观众，我希望 Demo 能展示从科研目标到多轮性能优化的完整闭环，以及 Constitution 阻止违规修改的瞬间。

---

## 4. Implementation Decisions

### 4.1 总体架构

遵循 Spec §4.2/§35 的逻辑架构，落地为：**单一 Claude Code 窗口（执行器）+ 多角色 Skill + Python 确定性守卫层 + 受控执行后端**。具体职责划分：

| 层 | 职责 | 归属 |
|---|---|---|
| 推理层 | 读证据、形成诊断/假设、改代码、写摘要 | Claude Code 窗口 + Skills |
| 守卫层 | 状态机、策略合并、权限包、预检、审批门、决策引擎、Registry、审计 | Python `orchestration/` |
| 执行层 | 训练/评测进程、超时、资源采样、日志、ssh/scp | Python `runner.py` + domain adapter |
| 适配层 | 指标解析、误差分析、命令构造、领域策略 | `domain_adapters/ai_ilt/` |
| 记忆层 | 宪法/语义/情景/工作四层 + Context Builder | `constitution/` `memory/` `state/` + `context_builder.py` |

> 关键原则（Spec §4.1, §28.3）：任何约束不得只存在于 prompt/skill。关键约束必须同时存在于 Constitution、Policy Engine、执行权限、Reviewer、自动测试五处。

### 4.2 仓库拓扑与 Git 生命周期

```
D:\codesforOpenCode\
├── loop-engineering\            # Cobus fork —— 方法论参考，只读借用（不改）
├── codes\lithobench-main\       # 领域仓库（ILT）—— 首次 git init + baseline commit
└── model-optimize-loop\         # 本框架仓库（本 PRD 所在，独立 git init）
```

- **领域仓库**：`codes/lithobench-main` 一次性 `git init`，`.gitignore` 排除 checkpoints/data，做 baseline commit（记录当前稳定状态）。**不得 reset/checkout 清理已有实验**。
- **两级隔离**（Spec §10 + Q3）：
  - 配置级/单文件脚本级改动 → **in-place**，靠 Preflight 白名单守卫 immutable。
  - 多文件代码级改动（架构/损失）→ **worktree**：`git worktree add -b exp/EXP-XXXX workspaces/EXP-XXXX`，复用/移植 loop-worktree 的 manifest + sweep 逻辑。
- **提交规范**（Spec §10.3）：commit message 含 `[EXP-XXXX][TYPE] 说明` + Goal/Parent/Hypothesis/Files/Constitution 版本。大 checkpoint 走 artifact 归档，registry 记 URI+哈希。
- **回滚触发**（Spec §10.4）：改不可变文件、评测契约哈希变化、smoke test 失败、输出格式变化、结果不可解析、超预算、Reviewer 判无效、改动无法解释 → 自动回滚。

### 4.3 模块清单（deep modules，各自可隔离测试）

以下模块是框架的"深模块"——封装大量逻辑、暴露简单稳定接口、低频变更。新会话按此清单逐一实现。

**M1. schema（Pydantic 模型）**
- 输入：无（定义）
- 输出：`ResearchGoal`、`Candidate`（含假设块）、`ExperimentPlan`、`ExperimentRecord`、`Diagnosis`、`Decision`、`ResearchState`、`PermissionEnvelope`
- 接口：`validate(obj) -> obj`、`dump(obj) -> dict`
- 是全部其他模块的依赖底座。对应 Spec §7.1/§9.3/§14.2/§15.1。

**M2. policy_engine**
- 输入：constitution/*.yaml、policies/*.yaml、当前 goal、人工覆盖
- 输出：`PermissionEnvelope`（放行路径/工具、审批需求、停止条件、metric_policy 生效版）
- 接口：`load(goal) -> Envelope`、`resolve_conflict(layers) -> merged`、`evaluate(action, envelope) -> allowed/denied/needs_approval`
- 优先级链（Spec §16.2，收敛为三层，见 Q11）：Constitution > Domain > Experiment。human_override 并入 Constitution 层；competition_rules/global/goal/agent_suggestion 删除或并入（详见 Q11）。

**M3. approval_gate**
- 输入：实验计划（含 risk_level）、审批模式
- 输出：`approved / rejected / waiting_human`
- 接口：`check(plan, envelope) -> verdict`
- 风险映射（Spec §9.4）：L0/L1 免审；L2 视策略；L3 建议审；L4 强制审；L5 硬拒（Agent 不得执行）。人工输入经 `human_override.json` / CLI 通道，全部进审计。

**M4. preflight**
- 输入：experiment workspace、diff、config、manifest
- 输出：`{status, checks[], warnings[], approved_to_run}`
- 接口：`run(plan, workspace) -> report`
- 检查项（Spec §11）：immutable_paths、protected_symbols（AST/函数哈希）、config schema、Constitution manifest 哈希、数据集 manifest、单元测试、训练/评测 smoke test、显存预估、输出写权限、随机种子记录、环境快照。

**M5. decision_engine**
- 输入：baseline/parent/best 指标 + 当前实验结果 + 生效 metric_policy（含 trade_rules）
- 输出：`Decision`（KEEP_AS_BEST / KEEP_AS_CANDIDATE / REJECT / ROLLBACK / RUN_CONFIRMATION / CONTINUE_SEARCH / STOP_* / REQUEST_HUMAN_REVIEW）+ 理由 + 证据
- 接口：`evaluate(result, baseline, policy) -> Decision`
- 纯函数设计（输入输出确定），是本项目最核心、最值得完整测试的模块。
- 语义：两层判定——① hypothesis 层：是否触发 falsification_condition；② project 层：metric_policy（硬约束 + 主指标改善 + trade_rules 交换率 + primary_floor）。

**M6. registry（SQLite）**
- 输入：各类结构化记录（experiments/metrics/artifacts/decisions/resource_usage）
- 输出：查询接口 + events.jsonl 追加 + results.tsv 导出
- 接口：`insert_experiment`、`insert_metrics`、`insert_artifact`、`insert_decision`、`insert_resource_usage`、`get_lineage(id)`、`get_best(policy)`、`recent_experiments(n)`、`no_improvement_rounds()`、`export_tsv()`
- 对应 Spec §19。`research_state.json` 是当前状态 checkpoint（与 SQLite 分工：库=全部历史/审计，json=当前工作状态）。

**M7. state_manager**
- 输入：状态转换事件
- 输出：更新 `research_state.json` / `active_run.json`
- 接口：`transition(from_state, to_state, context)`、`restore() -> State`（系统重启后按 active_run.json 恢复，Spec §8.4）
- 对应 Spec §8.3 状态机：IDLE→LOAD_CONTEXT→VALIDATE_GOAL→SELECT_BASELINE→FORM_HYPOTHESIS→CREATE_PLAN→CREATE_WORKSPACE→APPLY_CHANGES→PREFLIGHT_REVIEW→RUN_TRAINING→RUN_EVALUATION→ANALYZE_RESULTS→POST_RUN_REVIEW→DECIDE→WRITE_MEMORY→UPDATE_STATE→IDLE/NEXT_LOOP。

**M8. runner（local + ssh 双后端）**
- 输入：`RunSpec`（workspace、entrypoint、config、环境、资源限制）
- 输出：进程结果、日志路径、资源采样、退出码分类（crash/timeout/OOM/NaN/...）
- 接口：`run(spec, backend) -> RunResult`、`stream_log(handle)`、`sample_resources()`、`fetch_results(remote_run_dir)`（scp 拉回 metrics.json）
- 后端：`local`（subprocess，默认测试）；`ssh`（`ssh host "cd remote && ..."`，远程已就绪，凭据后补）。
- 每次调用记录审计日志（timestamp/experiment_id/role/tool/arguments_hash/result_status/duration_ms，Spec §17.3）。

**M9. context_builder**
- 输入：state + memory + recent experiments + 当前假设
- 输出：`state/context_bundle.md`（Experiment Skill 每轮第一动作必读的最小上下文）
- 接口：`build(goal, state) -> markdown`
- 只加载：宪法摘要、当前 Goal、Best Run、最近 3–5 实验、与假设最相关的语义记忆、代码结构摘要、资源状态、当前 skill（Spec §18.3）。

**M10. domain_adapters/ai_ilt/**
- **adapter.py**：领域入口、命令构造（train/test 的受控调用）、环境/路径解析。参考 `codes/lithobench-main/lithobench/train.py`、`test.py`、`model.py`。
- **metric_parser.py**：把训练/评测输出解析为标准化指标（EPE/L2/PVB/runtime/peak_memory）。**注意**：Progress 文档中的 `reporting.py`/`reproducibility.py` 在 `codes/lithobench-main` 中**不存在**，adapter 必须基于当前 `model.py` 的 evaluate 结构化返回与 `train.py`/`test.py` 的实际输出构建，必要时补一个轻量结构化输出钩子。
- **error_analyzer.py**：corner/dense/isolated/line-end 分类、worst-case samples、pattern 分组指标（Spec §23.1）。
- **policy.yaml**：领域默认指标策略与交换率（见 4.5）。
- 通用核心不得含 ICCAD 路径/固定图尺寸/特定模型名（Spec §23.2）。

**M11. skills/（角色包装层）**
- `kickoff`：交互式 intake（见 4.10）。
- `experiment`：每轮执行协议（读 context_bundle → 读 envelope → 假设 → 改代码 → 预检 → 跑 → 诊断 → 决策 → 摘要）。
- `reviewer`：同窗口日常复核 + 派发独立只读子代理。
- `memory`：写语义/情景记忆。
- `reporting`：生成 Markdown 实验报告。
- 每个 SKILL.md 必含：当前角色、必读文件、可调用工具、禁止动作、输出 Schema、决策原则、证据要求、停止条件、上下文压缩重读规则（Spec §28.1）。

### 4.4 Schema 定义（决策核心形状，来自本会话，新会话照此实现）

**ResearchGoal**（Spec §7.1 + kickoff intake 产物）：
```json
{
  "goal_id": "GOAL-ILT-001",
  "title": "降低 AI-ILT 模型 EPE",
  "domain": "ai_ilt",
  "primary_metric": {"name": "EPE", "direction": "minimize", "target": 5.0},
  "secondary_metrics": [
    {"name": "L2",  "direction": "minimize", "max_standalone_regress": 0.10},
    {"name": "PVB", "direction": "minimize", "max_standalone_regress": 0.05}
  ],
  "trade_rules": [
    {"id": "primary_gain_offsets_secondary",
     "trigger": {"metric": "EPE", "improve_at_least": 0.05},
     "allow":   {"regress": {"L2": 0.10, "PVB": 0.10}}},
    {"id": "secondary_gain_offsets_primary",
     "trigger": {"metric": ["L2", "PVB"], "improve_at_least": 0.10},
     "allow":   {"regress": {"EPE": 0.01}}}
  ],
  "hard_constraints": [
    {"name": "runtime_ms", "max": 30000},
    {"name": "peak_memory_gb", "max": 22}
  ],
  "primary_floor": {"EPE": 8.0},
  "constraints": {"max_iterations": 20, "max_gpu_hours": 120, "max_single_run_hours": 12},
  "frozen_scope": "constitution/immutable_paths.yaml",
  "approval_mode": "risk_based",
  "baseline": {"model": "dev/KAUNetILT.py", "config": "config/lithosimple.txt", "checkpoint": "..."},
  "execution": {"backend": "local", "ssh_host": null, "ssh_user": null, "remote_path": null},
  "stop_policy": {"no_improvement_rounds": 3},
  "status": "ACTIVE"
}
```

**Candidate**（Q4 假设驱动核心）：在 Progress 的 `{changes, description}` 之上扩展：
```json
{
  "experiment_id": "EXP-0042",
  "parent_run_id": "EXP-0038",
  "type": "LOSS_CHANGE",
  "risk_level": "L2",
  "hypothesis_block": {
    "observation": "验证集 EPE 在 epoch 80 后停滞，corner 类样本占错误 41%",
    "diagnosis": "当前损失对局部边界/角点惩罚不足",
    "hypothesis": "增加 corner-aware boundary loss（权重 0.1）可降低 corner EPE 且不显著恶化 PVB",
    "change": "losses/corner_loss.py + config 权重 0.1",
    "expected_outcome": {"EPE": "-0.3 or better", "PVB": "regression < 2%"},
    "falsification_condition": "EPE 改善 < 0.1 或 PVB 退化 > 5%"
  },
  "variables_changed": {"primary": 1, "exploratory": false},
  "changes": {"loss.weight": 0.1},
  "description": "corner-aware boundary loss 实验"
}
```
- 强制规则（Q4 定案）：`type ∈ {LOSS_CHANGE, ARCHITECTURE_CHANGE, TRAINING_STRATEGY_CHANGE}` 时 `hypothesis_block` 必填；`type = HYPERPARAMETER_SEARCH` 时可选降级（仅填 `hypothesis` 一句话）。`variables_changed.primary` 必须 =1，多变量必须 `exploratory: true`。

**Decision**（Spec §15.1）：
```json
{
  "experiment_id": "EXP-0042",
  "decision": "RUN_CONFIRMATION",
  "reason": "EPE improved significantly but only one seed available",
  "evidence": ["EPE 5.60 -> 5.26", "PVB regression 0.8%"],
  "hypothesis_outcome": "CONFIRMED",
  "next_experiment": {"type": "CONFIRMATION_RUN", "seeds": [2026, 2027, 2028]}
}
```
决策类型全集：KEEP_AS_BEST / KEEP_AS_CANDIDATE / REJECT / ROLLBACK / RUN_CONFIRMATION / RUN_ABLATION / CONTINUE_SEARCH / REVISE_HYPOTHESIS / STOP_TARGET_REACHED / STOP_BUDGET_EXHAUSTED / REQUEST_HUMAN_REVIEW。

### 4.5 策略体系

- **metric_policy + trade_rules**：见 4.4 ResearchGoal。语义（Q4+ 定案）：
  - 接受为 run ⇔ 硬约束全过 且（主指标改善≥min_improvement 且辅指标各自 ≤standalone 上限）**或**（某条 trade_rule 被触发且其 allowance 覆盖所有劣化指标）；
  - 交换率按**逐指标分别上限**判定（非加权总劣化）；
  - `primary_floor` 绝对底线，任何 trade_rule 不得豁免；
  - 被 trade_rule 接受但主指标退化的运行 → KEEP_AS_CANDIDATE 入 Pareto front，不顶 Best。
- **风险/审批**（Spec §9.4）：L0/L1 免审，L2 视 policy，L3 建议审，L4 强制审，L5 硬拒。写 `policies/approval_policy.yaml`。
- **预算/停止**（Spec §15.4）：`max_iterations`、`max_gpu_hours`、`max_single_run_hours`、连续 N 轮无显著改善即停；满足任一条件可终止。写 `policies/stop_policy.yaml`。
- **Policy 优先级**（Spec §16.2，收敛为三层，见 Q11）：Constitution > Domain > Experiment。human_override 并入 Constitution 层；competition_rules/global/goal/agent_suggestion 删除或并入（详见 Q11）。

### 4.6 循环状态机（单轮 pipeline）

```
1  context_builder 装配 context_bundle.md（Skill 首读）
2  读 Best 的 EPE·PVB·L2 + 收敛曲线 + corner/dense 误差分布
3  形成 diagnosis（必须引用证据，Spec §14.3）
4  写可证伪假设（4.4 Candidate）
5  风险定级 L0–L5 → approval_gate 判定
6  policy_engine 输出 envelope（放行路径/工具/审批/停止）
7  建 worktree（代码级）或 in-place（配置级，Preflight 守卫）
8  最小改动（最小变量原则）
9  preflight：immutable_paths / protected_symbols / config schema / manifest hash / smoke test
10 runner 受控训练 + 流式监控 loss·LR·grad·GPU·显存·NaN
11 固定评测契约评测
12 metric_parser 解析 → 全局 + 子集分析
13 registry 记账（metrics/artifacts/decisions/resource_usage）
14 诊断引擎：vs baseline / best / parent，worst samples
15 审查：确定性守卫（预检已挡）+ 同窗口 reviewer skill（日常）+ 独立子代理（晋级/高风险）
16 decision_engine：KEEP/REJECT/ROLLBACK/CONFIRM/CONTINUE/STOP（对照证伪 + metric_policy）
17 写 episodic 摘要（200–500 字）
18 state_manager 更新 research_state.json / active_run.json
19 context_builder 压缩 → 下一轮
```
终止：目标达到 / 迭代上限 / GPU 预算 / 连续 N 轮无改善 / 风险升高 / 人工停止 / 无新可验证假设。

### 4.7 审查分层（Q8 定案）

| 层 | 执行者 | 触发 | 成本 |
|---|---|---|---|
| ① 确定性守卫 | Python（preflight + registry 哈希） | 每次实验必跑 | 零 LLM |
| ② 日常复核 | 同窗口 reviewer skill | 每轮 POST_RUN_REVIEW | 低 |
| ③ 晋级/高风险复核 | 独立只读子代理（read-only 工具 + 独立指令） | 仅 L3+ 改动 且 KEEP_AS_BEST/promotion | 高，按需 |

审查清单（Spec §20.3）：是否改冻结模块、是否改数据划分、是否改主指标、是否数据泄漏、是否改有效 batch、是否只报最佳 seed、是否未记录后处理、是否缺 config/环境/artifact、是否与假设一致、是否重复失败实验、结论是否有证据支撑。

### 4.8 记忆与 Context Builder（Q10 定案）

```
constitution/*.yaml           # 宪法层：恒载（Q9 已定）
memory/semantic/*.md          # 语义层：稳定知识，检索按需加载
memory/episodic/EXP-XXXX.md   # 情景层：每实验 200–500 字（Hypothesis/Change/Result/
                              #         Decision/Evidence/Lessons/Next），结构化部分在 SQLite
state/research_state.json     # 工作层：goal/best/active_run/预算/黑名单
state/active_run.json         # 每步状态转换更新（断点恢复）
orchestration/context_builder.py → state/context_bundle.md   # 每轮唯一入口文档
```
- v1 **不引** loop-context：其熔断/停滞检测用 SQLite 查询复现（`SELECT 最近 N 轮主指标是否改善`），Decision Engine 的终止条件本就要做。
- 上下文压缩后按 Spec §28.2 重读：constitution + research_state + active policy + experiment plan。

### 4.9 执行后端（Q5/Q6 定案）

- **local**：subprocess 调用 `codes/lithobench-main` 的 train/test 入口，Windows 原生（RTX 4070 8GB）跑 smoke test / 短实验。
- **ssh**：`ssh host "cd /remote/lithobench-main && python train.py ..."`，stdout 流式回传；资源采样走 `ssh host nvidia-smi`；结果 `scp` 拉回本地 `runs/EXP-XXXX/`。远程凭据（host/user/path）后补，runner 预留配置占位。
- 代码同步：实验改动本地 commit → `git push` → 远程 `git pull`；数据/checkpoint 一次性预置远程，不进 git。
- MCP servers（training/evaluation/gpu/artifact）**后置到 Demo 阶段**（Spec §17 原则先行：结构化参数、超时、幂等、审计、最小权限）。

### 4.10 启动接口：Kickoff Intake（本 PRD 的关键新增设计）

**触发**：用户输入 `/loop-start` 或"开始一个研究循环"，或 Experiment Skill 被调用但 `state/research_goal.json` 不存在时。

**skills/kickoff/SKILL.md** 执行交互式 intake，一次一个问题、带默认值（默认来自 `policies/domain/ai_ilt.yaml` 与 global_policy），请使用者补全所有 loop 需要的信息：

| # | 收集项 | 默认值 | 必填 |
|---|---|---|---|
| 1 | goal_id / title / domain | GOAL-ILT-001 / 自动 / ai_ilt | 是 |
| 2 | 主指标 name / direction / target | EPE / minimize / 当前基线值 | 是 |
| 3 | 次指标列表 + standalone 退化上限 | L2:0.10, PVB:0.05 | 是 |
| 4 | trade_rules 交换率 | primary_gain_offsets_secondary + secondary_gain_offsets_primary | 可改 |
| 5 | hard_constraints（runtime/显存） | 30000ms / 22GB | 可改 |
| 6 | primary_floor 底线 | EPE 8.0 | 可改 |
| 7 | 预算（迭代/GPU小时/单轮小时） | 20 / 120 / 12 | 是 |
| 8 | Baseline（模型变体/config/checkpoint） | 从 `codes/lithobench-main/dev/` 枚举选择 | 是 |
| 9 | 冻结范围确认 | `constitution/immutable_paths.yaml` 默认集，可追加 | 是 |
| 10 | 允许的实验类型 | 全部 10 类 | 可改 |
| 11 | 审批模式 | risk_based | 可改 |
| 12 | 执行后端 | local（ssh 凭据后补） | 是 |
| 13 | 停止条件（连续 N 轮无改善） | 3 | 可改 |

流程：逐问收集 → `schemas/research_goal.schema.json` 校验 → 写 `state/research_goal.json` + 初始化 `research_state.json` → 预检 goal 约束自洽（预算/指标）→ 输出"loop 启动包"（goal + 生效 envelope）→ 移交 Experiment Skill。全部人工输入进审计。

---

## 5. 参考本地代码/文件（新会话据此对接）

> 本节是作者显式要求的引用清单。实现时**必须实际打开这些文件**确认接口，而非凭记忆假设。

### 5.1 需求与现状（必读）

| 文件 | 用途 |
|---|---|
| `D:\codesforOpenCode\codes\Loop_Engineering_Specification_v1.0.md` | 权威需求，本 PRD 每模块对应其章节 |
| `D:\codesforOpenCode\codes\ILT_Loop_Engineering_Progress.md` | 前期 config 级实现的现状描述与模块布局（loop_engineering 子包） |
| `D:\codesforOpenCode\CLAUDE.md` | **关键约定**：L2/PVB 计算必须 LithoBench 标准（0.5 二值化 ×255 + torch.norm(p=2)）；KAN-ILT 输出 [0,1] sigmoid；1x1 屏蔽层/输出层不可替换；BatchNorm→GroupNorm |

### 5.2 前期实现（设计先例；注意可用性）

| 文件 | 内容 | 本 PRD 用法 |
|---|---|---|
| `D:\litho\lithobench\loop_engineering\`（schema.py/profiles.py/runner.py/selector.py/ledger.py/proposer.py/cli.py） | Progress 的 config 级循环引擎 | **⚠️ 本会话环境中该目录不存在**。若你在其他机器有它，移植其 schema/runner/selector/ledger 逻辑为 M1/M5/M6/M8；若拿不到，按本 PRD 4.3 从零实现 |
| `D:\codesforOpenCode\loop-engineering\tools\loop-worktree\src\worktree.ts` | worktree manifest/create/mark/cleanup/gc | 移植其逻辑为 Q3 代码级隔离（或直接引其 npm 包） |
| `D:\codesforOpenCode\loop-engineering\docs\primitives.md` | maker/checker、state/memory 原语 | 设计参考（Q8 审查分层） |
| `D:\codesforOpenCode\loop-engineering\patterns\registry.yaml` | pattern 元数据（cadence/risk/human_gates/cost） | 借鉴其元数据结构到 experiment_policy/risk 配置 |
| `D:\codesforOpenCode\loop-engineering\starters\minimal-loop\STATE.md.example` + `LOOP.md` | 状态文件模板 | 借鉴到 state/*.json 与 README |

### 5.3 领域仓库对接（`codes/lithobench-main`，训练/评测真实入口）

| 文件 | 用途 |
|---|---|
| `lithobench/train.py` | 训练入口（Runner 调用） |
| `lithobench/test.py` | 评测入口（Runner 调用） |
| `lithobench/model.py` | `ModelILT.evaluate()` 结构化返回（adapter/metric_parser 的输入） |
| `lithobench/dataset.py`、`lithobench/evaluate.py` | 数据加载/评测逻辑（manifest/契约哈希依据） |
| `config/lithosimple.txt` | Litho 参数（KernelNum=24, TargetDensity=0.225, DoseMax=1.02） |
| `dev/` | 被调优的模型变体（KAUNetILT*.py、KAGNE2EILT*.py、eval_morphkanilt*.py）——Baseline 候选 |
| `dev/MetalSet_*/` | 既有实验输出布局（runs 目录结构参考） |
| ⚠️ **不存在**：`lithobench/reporting.py`、`lithobench/reproducibility.py` | Progress 文档提到但本仓库没有；metric_parser 需基于 model.py 现有输出构建，或补轻量结构化输出钩子 |

### 5.4 指标约定与消融先例

| 文件 | 用途 |
|---|---|
| `codes/kan_ilt/evaluation/ilt_evaluation.py`、`utils/evaluation.py`、`utils/losses.py` | L2/PVB/EPE 计算实现与 loss 约定（evaluation_contract.yaml 编码依据） |
| `codes/kan_ilt/configs/config.py` | 超参组织方式（experiment_config 模板参考） |
| `codes/kan_ilt/train.py` | TwoStageTrainer（DSR 预训练+精炼）——训练策略类实验的对象 |
| `D:\codesforOpenCode\LithoArena\a_phase.py`、`ablation_grid.py`、`operators/` | 消融方法与网格搜索先例（后期 Ablation Planner 参考） |

---

## 6. Testing Decisions

**测试原则**：只测外部行为（接口契约），不测实现细节。每个深模块以黑盒方式喂入构造输入、断言结构化输出。

**测试模块与要点**：

| 模块 | 关键测试 |
|---|---|
| M1 schema | ResearchGoal/Candidate 校验：缺假设块拒绝 L2+ 类型；多变量未标 exploratory 拒绝；trade_rules 结构非法拒绝 |
| M2 policy_engine | 三层合并；envelope 正确输出放行/拒绝/审批；人工覆盖（并入 Constitution）压过 Domain；experiment 层声明文件放行、领域冻结拒绝 |
| M3 approval_gate | L0/L1 放行、L3 建议审、L4 强制审、L5 硬拒 |
| M4 preflight | 改 immutable_paths → REJECT；protected_symbols 哈希变化 → REJECT；允许目录 → PASS |
| M5 decision_engine | **核心**：主指标改善+辅指标达标→KEEP；主指标无改善→REJECT；主指标改善5%辅指标劣化10%（trade_rule1 触发）→接受；辅指标改善10%主指标劣化1%（trade_rule2 触发）→接受；主指标劣化超 primary_floor→任何 trade_rule 不豁免→REJECT；单 seed 结构改动→RUN_CONFIRMATION；falsification 触发→FALSIFIED |
| M6 registry | lineage 查询（父链）；best 选择；no_improvement_rounds 判定；TSV 导出；events 追加不可改写 |
| M7 state_manager | 断点恢复（active_run.json → 正确状态）；非法转换拒绝 |
| M8 runner | fake 命令：正常/非零退出（crash）/超时（timeout）/缺指标（invalid）；local 与 ssh 命令构造正确 |
| M9 context_builder | 只含最小字段；不含完整历史 |
| M10 metric_parser | 用构造的评测输出解析出正确 EPE/L2/PVB/runtime/peak_memory |

**先例**：`D:\codesforOpenCode\LithoArena\tests\`（逐算子单元/集成测试）；`D:\codesforOpenCode\codes\lithobench-main\dev\tests\`。测试框架 pytest，AAA 结构。

---

## 7. Out of Scope（v0.1 不做）

- MCP servers 全套（training/evaluation/gpu/artifact）——后置到 Demo 阶段。
- 多 GPU 并行调度；容器化（Docker）。
- 独立 Reviewer 模型/进程常驻——仅在晋级/高风险时按需派发只读子代理。
- Ablation Planner + 论文数据准备（Spec §24）——后续 Phase。
- 跨领域适配（ONN/材料/生物）——Phase 5。
- 引入 MLflow/W&B、LangGraph、Celery/Redis 队列。
- 接入 loop-context/loop-audit 等 npm 工具。
- 自动发表论文；无预算无限迭代。

## 8. 开放项（进入实现时确认）

1. `codes/lithobench-main` 的 `model.py` evaluate 返回结构需实读确认（metric_parser 输入契约）。
2. `codes/lithobench-main` 中用户正在调优的具体模型变体/checkpoint（Baseline 选择）。
3. SSH 远程凭据（host/user/path）与远程目录布局。
4. 本地 smoke test 用的最小数据规模（MetalSet 全量 vs 缩样本）。
5. `min_improvement`、`max_gpu_hours` 等数值的最终取值（默认 0.02 / 120）。

---

## 9. 新会话实现指引（照此执行）

**步骤 1：初始化仓库**
- `git init` `D:\codesforOpenCode\model-optimize-loop`；`git init` `D:\codesforOpenCode\codes\lithobench-main`（.gitignore 排除 checkpoint/data），各做 baseline commit。

**步骤 2：搭骨架（Phase 0）**
- 按 4.2 目录树建空结构 + `pyproject.toml` + `CLAUDE.md`（入口索引：必读文件、禁止改动目录、状态文件位置、可用 skills、审查命令、压缩后重读最小集，Spec §5.1）。
- 写 `constitution/`（immutable_paths/protected_symbols/evaluation_contract/reproducibility_rules）。
- 写 `schemas/`（JSON Schema）+ `orchestration/schema.py`（Pydantic 模型）。
- 写 `policies/`（global/experiment/resource/stop/approval/domain/ai_ilt）。

**步骤 3：实现守卫层（Phase 0，优先 M5 核心）**
- 按测试优先（TDD）：M1 schema → M5 decision_engine → M2 policy_engine → M3 approval_gate → M4 preflight → M6 registry → M7 state_manager → M9 context_builder。每模块先写 pytest（见 §6）再实现。

**步骤 4：实现执行层（Phase 1）**
- M8 runner（local backend 先行，ssh 后置）+ M10 domain adapter（metric_parser 基于 `model.py` 实际输出）。
- 用 fake/lit 命令跑通一次最小循环（不开真训练）。

**步骤 5：实现 Skills 与 kickoff**
- 写 `skills/kickoff`（4.10 交互式 intake）、`experiment`、`reviewer`、`memory`、`reporting` 五个 SKILL.md。
- 在 Claude Code 中 `/loop-start` 验证：intake 逐问收集 → 生成 research_goal.json → 输出启动包。

**步骤 6：真实闭环验证（Phase 1 完成）**
- 本地（RTX 4070）跑一个缩短版 smoke 实验，验证 pipeline 全流程 + registry 记账 + 报告输出。
- 达到 Spec §33 验收：权限测试（改 evaluation/core_metrics.py 被拒）、恢复测试（中断恢复）、上下文遗忘测试（清上下文后仍能读冻结范围/Goal/Best）、决策测试（构造各场景验证 Decision）。

**完成判据**：`pytest` 全绿 + 一次真实本地 5 轮闭环 + 产出第一份 `reports/EXP-XXXX.md` 与 `state/research_goal.json`。

---

## 10. 附录：目录骨架（v0.1 目标形态）

```
model-optimize-loop/
├── PRD.md  README.md  CLAUDE.md  pyproject.toml
├── constitution/      # constitution.md, immutable_paths.yaml, protected_symbols.yaml,
│                      # evaluation_contract.yaml, reproducibility_rules.yaml
├── policies/          # global_policy.yaml, experiment_policy.yaml, resource_policy.yaml,
│                      # stop_policy.yaml, approval_policy.yaml, domain/ai_ilt.yaml
├── schemas/           # research_goal/candidate/experiment_plan/experiment_record/
│                      # diagnosis/decision/research_state .schema.json
├── orchestration/     # schema.py, policy_engine.py, approval_gate.py, preflight.py,
│                      # decision_engine.py, registry.py, state_manager.py,
│                      # context_builder.py, runner.py
├── skills/            # kickoff/ experiment/ reviewer/ memory/ reporting/（各含 SKILL.md）
├── domain_adapters/ai_ilt/   # adapter.py, metric_parser.py, error_analyzer.py, policy.yaml
├── memory/            # semantic/ episodic/
├── state/             # research_goal.json, research_state.json, active_run.json
├── registry/          # experiments.db, events.jsonl, results.tsv
├── templates/         # experiment_report.md, experiment_summary.md
├── workspaces/        # 代码级实验 worktree 挂载（Q3）
├── reports/  logs/  tests/
```
