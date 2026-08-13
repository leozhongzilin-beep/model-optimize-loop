# model-optimize-loop

**Loop Engineering for AI Research** —— 一个让 AI 在明确目标、科研约束与资源预算下**持续自主迭代优化模型**的研究工程框架。

首个验证场景：**AI-ILT**（持续优化 ILT 模型的评价指标）。

> 停止手动 prompt。设计一个 loop，让它替你持续做科研。

---

## 这是什么

传统科研迭代是"改配置 → 跑训练 → 看日志 → 手工记结果 → 凭经验决定下一步"，存在五类问题：
人工操作密集、决策依赖个人经验、长期上下文易丢失、科研规范难保证、实验知识无法累积。

本框架把这一过程工程化为**受约束的自主科研循环**：

```
Observe → Diagnose → Plan → Execute → Evaluate → Review → Learn
```

并全程保持六项一致性（Spec §2.1）：

| 一致性 | 含义 |
|---|---|
| 目标一致 | 每轮实验服务 `state/research_goal.json` 的主/次指标 |
| 约束一致 | Constitution + Policy + 审批门强制科研规范 |
| 实验可追踪 | SQLite Registry 完整记录，可回答"谁/何时/为何改了什么" |
| 代码可回滚 | 冻结文件被改/评测契约漂移/无效结果 → 自动回滚 |
| 结果可复现 | 保留实验具备完整 commit/config/seed/环境/hash |
| 知识可累积 | 每实验 200–500 字情景记忆 + 语义知识库 |

设计依据：[PRD.md](PRD.md)（Q1–Q10 决策日志 + 深模块接口 + Schema + 构建顺序）；
权威需求：[Loop_Engineering_Specification_v1.0.md](../../codes/Loop_Engineering_Specification_v1.0.md)。

---

## 架构

**单一 Claude Code 执行窗口 + 多角色 Skill + Python 确定性守卫层 + 受控执行后端。**

| 层 | 职责 | 归属 |
|---|---|---|
| 推理层 | 读证据、诊断、形成假设、改代码、写摘要 | Claude Code 窗口 + `skills/` |
| 守卫层 | 状态机、策略合并、权限包、预检、审批门、决策引擎、Registry、审计 | `orchestration/`（Python） |
| 执行层 | 训练/评测进程、超时、资源采样、日志、ssh/scp | `orchestration/runner.py` + domain adapter |
| 适配层 | 指标解析、误差分析、命令构造、领域策略 | `domain_adapters/ai_ilt/` |
| 记忆层 | 宪法/语义/情景/工作四层 + Context Builder | `constitution/` `memory/` `state/` + `context_builder.py` |

> 关键原则（Spec §4.1, §28.3）：任何约束**不得只存在于 prompt/skill**，必须同时存在于
> Constitution、Policy Engine、执行权限、Reviewer、自动测试五处。

### 深模块（M1–M11，各自可隔离测试）

| 模块 | 文件 | 职责 |
|---|---|---|
| M1 schema | `orchestration/schema.py` | Pydantic 底座：ResearchGoal/Candidate+假设块/Decision 等 + 强制校验 |
| M2 policy_engine | `orchestration/policy_engine.py` | 3 层策略合并（Constitution>Domain>Experiment，human_override 并入宪法层）→ PermissionEnvelope |
| M3 approval_gate | `orchestration/approval_gate.py` | L0–L5 风险→审批矩阵；L5 硬拒 |
| M4 preflight | `orchestration/preflight.py` | 训练前确定性守卫（路径/符号/契约/manifest/smoke） |
| M5 decision_engine | `orchestration/decision_engine.py` | **纯函数决策核心**（本框架最核心） |
| M6 registry | `orchestration/registry.py` | SQLite 五表 + events.jsonl 审计 + results.tsv 导出 |
| M7 state_manager | `orchestration/state_manager.py` | 状态机 + `active_run.json` 断点恢复 |
| M8 runner | `orchestration/runner.py` | local/ssh 双后端、异常分类、资源采样、scp |
| M9 context_builder | `orchestration/context_builder.py` | 每轮最小上下文包 → `state/context_bundle.md` |
| M10 domain adapter | `domain_adapters/ai_ilt/` | 命令构造 / 指标解析 / 误差分析 / 领域策略 |
| M11 skills | `skills/` | kickoff / experiment / reviewer / memory / reporting 五角色（已注册 frontmatter + `/loop-start` 命令） |
| M12 rollback | `orchestration/rollback.py` | **RollbackExecutor**：确定性回滚（worktree `git reset` / in-place `git checkout`）+ registry 记账 + 状态机 `→ROLLBACK→IDLE` |
| M13 learn | `orchestration/learn.py` | **经验记忆**：`learn()` 写 `memory/experience.jsonl`（append-only）+ `match_experience()` 标签过滤+词重叠检索 + `python -m orchestration.learn --diagnose ...` CLI（Round 0 经验匹配） |

### Phase System（dyq 分支新增 — 两级状态机）

**Level 1: Global Research Phase**（`state/research_plan.yaml`，P0–P5 六阶段：Diagnosis & Baseline →
Architecture → Training → Loss → HPO → Verification），由以下模块确定性执行：

| 模块 | 文件 | 职责 |
|---|---|---|
| phase_manager | `orchestration/phase_manager.py` | 阶段状态机：`check_experiment`（阶段允许/禁止类型硬拦截）、Exit Gate 评估、有证据的 Phase Reopen、`phase_context()` 供 context_builder 注入 |
| search_table | `orchestration/search_table.py` | 结构化实验特征表：`build_feature_table` / `filter_by_phase` / `feature_matrix` |
| hpo_adapter | `orchestration/hpo_adapter.py` | 可插拔 HPO backend（`HPOSearchSpace` + `RandomSearch` + `HPOAdapter`），从 policy 的 tunable_params 自动构造搜索空间 |

- preflight 新增 `phase_policy` 检查（**第一道门**）：阶段不允许的实验类型直接 FAIL
- context_builder 新增 `build_phase_context()`：Experiment Agent 只看到当前阶段信息，未来阶段目标被确定性过滤
- 阶段切换通过 `advance_phase`（Exit Gate 满足）或 `request_reopen`（有证据重开，禁止无证据跳阶段）

### 机制诊断系统（dyq 分支新增 — M7 Mechanism-driven Diagnosis）

把"final metric 只是结果"变成"训练过程告诉我们为什么"。SKILL 强制每轮 8 步诊断
（Observe → 表征动力学 → 定位误差来源 → 用内部过程解释最终指标 → 竞争假设 → 证据质量 →
下一个科学问题 → 证伪实验设计）。

| 模块 | 文件 | 职责 |
|---|---|---|
| diagnostic_gate | `orchestration/diagnostic_gate.py` | 诊断完备性门：`check_diagnostic_gate` 强制必查项（缺梯度数据/遥测不足 → 不放行推理类实验） |
| mechanism_memory | `orchestration/mechanism_memory.py` | 机制知识库（`memory/mechanisms.jsonl`）：假设登记/置信度更新/血统追踪/竞争解释，context_builder 每轮注入活跃假设 |
| stage_analyzer | `orchestration/stage_analyzer.py` | NH_ILT 多阶段诊断：`diagnose_stage1/2/3` + `analyze_error_propagation`（跨阶段误差传播）+ `diagnose_all_stages` 定位 bottleneck |
| training_dynamics_analyzer | `orchestration/training_dynamics_analyzer.py` | 统计训练行为分类器：曲线分段/斜率/plateau/振荡 + 16 类动力学标签（UNDERFITTING/OVERFITTING/GRADIENT_CONFLICT/STAGE_MISMATCH…） |
| loss_contribution_analyzer | `orchestration/loss_contribution_analyzer.py` | 多损失项动力学分析：各 loss 项贡献、损失竞争、损失-指标对齐（Pearson 相关） |
| training_telemetry | `orchestration/training_telemetry.py` | 结构化训练遥测数据层：loss 分量曲线/梯度范数/更新比/掩膜统计/数值健康，按 phase 配置采样密度 |
| diagnostic_playbook | `memory/diagnostic_playbook.yaml` | 症状→诊断流程手册（9 类症状：loss 不降/过拟合/梯度爆炸/消失/种子方差大/二值化失败…，各含 check/possible_causes/disambiguation） |

- `decision_engine` 新增机制闸门：连续 3 次无新机制认识的参数扫描 → `REVISE_DIAGNOSIS`
  （`PARAMETER_SWEEP_WITHOUT_MECHANISM`，Phase P4 HPO 豁免）
- `learn()` 新增 M7 机制字段（mechanism / hypothesis_id / diagnostic_signature / counter_evidence…）
- Reviewer 清单新增 6 项 M7 机制证据审查（无训练过程证据的"过拟合"结论 → `REVISE_DIAGNOSIS`）

### 多种子确认（dyq 分支新增）

- `BestRunV2` 区分 `single_observation / confirmed / final` 三级置信度（seed_count / mean_metrics / std_metrics / seed_ids）
- `paired_seed_comparison()`：per-seed 配对差值（而非独立均值）比较候选 vs 现任，多数种子胜且 ≥2 seed 才 promoted
- `should_require_confirmation()`：单 seed 结构改动（ARCH/LOSS/TRAINING）必须多种子复验；单 seed HPO 冲 Best 需 ≥3 seed
- `ConfirmRun`：paired_deltas / win_count / loss_count / promoted 落库

---

## 目录结构

```
model-optimize-loop/
├── PRD.md  README.md  CLAUDE.md  TODO.md  pyproject.toml
├── constitution/      # 宪法: constitution.md, immutable_paths.yaml, protected_symbols.yaml,
│                      #        evaluation_contract.yaml, reproducibility_rules.yaml
├── policies/          # global / experiment / resource / stop / approval + domain/ai_ilt.yaml
├── schemas/           # *.schema.json（由 orchestration/export_schemas.py 从 Pydantic 导出）
├── orchestration/     # schema / policy_engine / approval_gate / preflight / decision_engine /
│                      # registry / state_manager / context_builder / runner / rollback / learn /
│                      # phase_manager / search_table / hpo_adapter / diagnostic_gate /
│                      # mechanism_memory / stage_analyzer / training_dynamics_analyzer /
│                      # loss_contribution_analyzer / training_telemetry / _common
├── .claude/commands/  # /loop-start（kickoff intake 入口）
├── skills/            # kickoff/ experiment/ reviewer/ memory/ reporting/（各含 SKILL.md + frontmatter）
├── domain_adapters/ai_ilt/   # adapter.py, metric_parser.py, error_analyzer.py, policy.yaml
├── memory/            # semantic/（稳定知识） episodic/（每实验摘要） experience.jsonl（learn 经验库，含种子经验）
│                      # *.md 经验沉淀（优化顺序/根因分析/seed过拟合/paired-seed比较/负面经验…）
│                      # diagnostic_playbook.yaml（M7 症状→诊断流程）+ MEMORY.md 索引
├── state/             # research_goal.json, research_state.json, active_run.json, context_bundle.md
│                      # research_plan.yaml（P0–P5 六阶段计划）, migration_report.md（历史实验迁移）
├── registry/          # experiments.db, events.jsonl, results.tsv
├── templates/         # experiment_report.md, experiment_summary.md
├── workspaces/        # 代码级实验 worktree 挂载
├── scripts/           # 远程训练/评测工具链（run_*.sh / launch_*.sh / eval_*.sh / remote_exec.py…）
├── reports/  logs/  tests/
```

---

## 部署

### 1. 获取框架

```powershell
git clone <repo-url> model-optimize-loop
cd model-optimize-loop
```

在整个项目树中的推荐落点（与领域仓库同级）：

```
Research\
├── model-optimize-loop\    # 本框架（你 clone 下来的位置）
└── codes\
    └── lithobench-main\    # 领域仓库（ILT 代码，需另外 clone）
```

> 框架通过 `domain_adapters/ai_ilt/policy.yaml` 中的 `repo_root` 字段指向领域仓库，
> 默认值 `../../codes/lithobench-main` 适配上述布局。若领域仓库在其他位置，修改该字段即可。

### 2. 安装依赖

```powershell
cd model-optimize-loop
pip install -e .[dev]
```

依赖项（见 `pyproject.toml`）：`pydantic>=2.0`、`PyYAML>=6.0`，开发依赖 `pytest`、`ruff`。
Python ≥ 3.10。

### 3. 验证部署

```powershell
pytest
```

389 tests 全绿即部署成功。

### 4. 配置领域仓库路径（如未使用默认布局）

编辑 `domain_adapters/ai_ilt/policy.yaml`：

```yaml
repo_root: "../../codes/lithobench-main"   # 改为你的实际路径
```

### 5. 配置宪法基线（首次）

宪法基线（immutable manifest + protected symbol hashes）在第一次 `preflight` 运行时自动记录到
`state/constitution_manifest.json` 和 `state/protected_symbol_baseline.json`。
无需手动操作——首次 `Preflight.run()` 会自动完成。

---

## 快速开始

### 启动一个研究循环

在 `model-optimize-loop` 目录启动 Claude Code，然后：

```
/loop-start
```

已注册为 `.claude/commands/loop-start.md`，可直接触发。`skills/kickoff/SKILL.md` 会**主动逐问收集**
（一次一问、带默认值）：目标、主/次指标、交换率、预算、Baseline、冻结范围、审批模式、执行后端、停止条件。
校验后写入 `state/research_goal.json`，输出"loop 启动包"（goal + 生效 envelope），移交 Experiment Skill。

### 每轮闭环（`skills/experiment/SKILL.md`）

```
读 context_bundle → 读 Best 指标 + 误差分布 → 诊断(必须引用证据) → 写可证伪假设
→ 风险定级 → 审批门 → 出 envelope → 建 worktree/in-place → 最小改动
→ preflight → runner 受控训练 → 固定契约评测 → metric_parser 解析
→ registry 记账 → 误差分析 → 审查 → decision_engine 决策 → 写摘要 → 更新状态 → 压缩 → 下一轮
```

### 常用命令

```powershell
pytest                                            # 全量测试
python -m orchestration.export_schemas            # 重新导出 schemas/*.schema.json
python -c "from orchestration.registry import Registry; \
print(Registry('registry').export_tsv())"         # 导出 results.tsv
python -c "from orchestration.registry import Registry; \
print(Registry('registry').recent_experiments(5))" # 最近实验
python -m orchestration.learn --diagnose "复杂testcase边缘 EPE 差" --top-k 5  # Round 0 经验匹配
```

---

## 决策语义（M5 decision_engine）

接受为 run ⇔ **硬约束全过** 且（**主指标改善 ≥ min_improvement** 且次指标各自 ≤ standalone 上限）
**或**（某条 **trade_rule** 被触发且其 allowance 覆盖所有劣化指标）。

- 交换率按**逐指标分别上限**判定（非加权总劣化）
- `primary_floor` 绝对底线，任何 trade_rule 不得豁免
- 被 trade_rule 接受但主指标退化 → `KEEP_AS_CANDIDATE`（入 Pareto front，不顶 Best）
- 单 seed 结构改动 → `RUN_CONFIRMATION`（多 seed 复验）；L3+ 晋级 → 独立只读审查
- **ROLLBACK（回滚）语义**：`REJECT` = 无收益但无害（改动保留）；`ROLLBACK` = 改动有害（撤销代码）。触发：运行失败（`CRASHED/TIMEOUT/OOM/NAN/INVALID`）、主指标越过 `primary_floor`、主指标明确恶化（相对变化 ≤ `-min_improvement`）且无 trade_rule 豁免
- **多种子确认（dyq）**：候选冲 Best 前经 `paired_seed_comparison` per-seed 配对比较，
  多数种子胜且 ≥2 seed 才 promoted；`BestRunV2` 三级置信度（single_observation / confirmed / final）
- **机制闸门（dyq，M7）**：连续 3 次无新机制认识的参数扫描 → `REVISE_DIAGNOSIS`（P4 HPO 豁免）；
  推理类实验遥测不足 → `REQUEST_DIAGNOSTIC_RUN`
- 决策类型：`KEEP_AS_BEST / KEEP_AS_CANDIDATE / REJECT / ROLLBACK / RUN_CONFIRMATION /
  RUN_ABLATION / CONTINUE_SEARCH / REVISE_HYPOTHESIS / REVISE_DIAGNOSIS / STOP_TARGET_REACHED /
  STOP_BUDGET_EXHAUSTED / REQUEST_HUMAN_REVIEW`

终止条件：目标达成 / 迭代上限 / GPU 预算 / 连续 N 轮无改善 / 风险升高 / 人工停止 / 无新可验证假设。
单次 `REJECT`/`ROLLBACK` 不中断 loop，但累计进 `no_improvement_rounds`（默认 3）→ 触发终止。

---

## 回滚机制（M12 RollbackExecutor）

- **提交纪律**：代码级 worktree **先 commit 再跑**（Spec §10.2）；配置级 in-place **不 commit**，改动存 `plan.changes`
- **动作**：worktree → `git reset --hard <parent_commit>`（丢弃实验 commit）；in-place → `git checkout HEAD -- <changed_files>`（撤销未提交工作树改动，不污染 git 历史）
- **触发源**：decision_engine（run 失败/回归/floor）→ ROLLBACK；preflight FAILED（不可变路径/契约漂移/smoke）→ 回滚；runner INVALID（不可解析/格式变化）→ 回滚；reviewer 协议类违规 → 回滚
- **reviewer 分层**：协议类违规（改冻结/数据泄漏/改动无法解释）→ 直接回滚；结果不可信类（缺字段/只报最佳 seed）→ `REJECT` + 复验，**不回滚**
- 已注册 artifact 不删除；registry 记 `ROLLED_BACK` 状态 + 决策；状态机 `→ROLLBACK→IDLE`

## 经验记忆（M13 learn）

- **记录触发矩阵（dyq 更新）**：`KEEP_AS_BEST`（确认）→ `confirmed=true`；同 seed 受控结构改动（`cur.seed==parent.seed`）± → `seed_controlled=true, outcome=±`；`KEEP_AS_CANDIDATE` → `primary_regressed=true`；**REJECT（指标有效）→ 作为负面经验记录**（失败实验也是信息，防止重试失败方向）；指标缺失的 REJECT → `inconclusive`；OOM → `resource_failure`；指标无效的 ROLLBACK → `invalid`；`REQUEST_HUMAN_REVIEW` → 不记录（未验证结果不污染经验库）
- **存储**：`memory/experience.jsonl`（append-only，git 跟踪）；确认后追加新记录，匹配按 `experiment_id` 去重、确认优先
- **检索**：`match_experience(metric, change_type, diagnosis_text)` → 标签过滤 + 诊断词重叠排序 → Top-K + match_score；负面经验同权返回但标注
- **检索 CLI（Round 0）**：`python -m orchestration.learn --diagnose "<症状串>" --top-k 5 [--json]`——kickoff 第一轮前初始诊断→匹配经验并并入首个 plan（见 `skills/kickoff/SKILL.md`）
- **种子经验**：`memory/experience.jsonl` 内置 5 条领域经验（每 epoch 评测 / 早停+best 权重 / (1−MS-SSIM)+L1 监督 / 边缘 ROI 加权 L2 / 两阶段保真权重递减），`metric="EPE"`，自动注入 top-3
- **Blacklist**：独立硬禁止层（`StateManager.add_blacklist`），kickoff/运行中用户指令写入，planner 关键词拦截；负面经验库不自动升级
- **M7 机制字段（dyq）**：每条经验可携带 mechanism / mechanism_evidence / hypothesis_id /
  diagnostic_signature / affected_stage / counter_evidence，与 `mechanism_memory` 机制库互通
- **Planner 接口**：`context_builder` 自动把匹配经验 + 黑名单 + 活跃机制假设注入 `context_bundle.md`——planner 无论谁当（窗口内 experiment skill 或后期 codex 等外部执行器）都自动获得经验上下文

---

## 保护机制（三层，全部由 Python 确定性执行）

| 层 | 机制 | Preflight 检查 |
|---|---|---|
| 路径保护 | `immutable_paths.yaml` deny_write | 改冻结文件 → 训练前自动拒绝 |
| 符号保护 | `protected_symbols.yaml` AST 函数 hash | 关键函数 hash 变化 → 拒绝 |
| 行为契约 | `evaluation_contract.yaml` manifest hash | 契约漂移 → `INVALID_BY_CONSTITUTION_DRIFT` + 回滚 |

默认不可变：测试集、Ground Truth、评测指标实现、数据划分、种子策略、`config/lithosimple.txt`、
`lithobench/**`、checkpoint/数据文件。可编辑：`dev/**`（模型变体）、`losses/**`、`configs/**`。

---

## 领域适配（ai_ilt → SL_ILT）

`domain_adapters/ai_ilt/` 基于 `codes/lithobench-main` 的**实际**入口构建（PRD §5.3）：

- **adapter.py**：`lithobench/train.py` / `test.py` 命令构造（`-m/-a/-i/-t/-o/-s/-n/-b/-j/-p/-l/--shots/--no-finetune`）+ 参数白名单校验
- **metric_parser.py**：解析 `[Initialized]: L2 …; PVBand …; EPE …; Runtime …s` 控制台输出 → 标准化指标
  （该领域仓 `model.py::evaluate()` 仅打印、无 `reporting.py`/`reproducibility.py`，故基于实际输出解析）
- **error_analyzer.py**：worst-case / corner / dense / isolated / line-end 分类 + 分组指标
- **policy.yaml**：领域默认指标策略、trade_rules、模型变体、可调参数白名单

**dyq 分支已把宪法/策略整体切换到 SL_ILT 部署形态**（`repo_root: ".."`，即本仓库所在
NH_ILT-2.0.1 领域仓）：

- **评测契约（evaluation_contract.yaml）**：冻结 SL_ILT 光刻物理（`ilt/litho.py` /
  `ilt/holography.py` / `ilt/evaluation.py`）；基准锁定 **MetalSet**（10 个 ICCAD-2013 M1
  tile，ViaSet/StdMetal/StdContact 被 CLI 拒绝）；L2/PVB 采用与官方实现一致的
  sum-of-squares 计数形式（与 ×255 norm 单调等价，排名一致）
- **符号保护（protected_symbols.yaml）**：新增 SL_ILT 物理与评测符号（`LithoSim.forward/backward`、
  `blockmul`、`aerial_image`、`official_metrics`、`HolographicSynthesis.field_to_gray` 等）
- **模型变体**：`dev/SLILTBaseline.py`、`dev/SLILTWide.py`（替换原 KAUNetILT 系列）
- **可调参数白名单**：新增 SL_ILT 专属旋钮（`model_base` / `model_depth` / `w_l2` / `w_pvb` /
  `w_bin` / `w_field` / `w_edge` / `beta_start` / `beta_end` / `holo_eps_rel` / `holo_support_rel`）

**关键约定**：L2/PVB 必须 LithoBench 标准（0.5 二值化 ×255 + `torch.norm(p=2)`）；评测契约 hash 变化即实验无效。

---

## 测试

```powershell
pytest          # 全量测试（M1–M13 单元 + pipeline 集成 + 回滚调度/报告/守卫 + 归因闭环 + Phase System + M7 机制诊断）
```

只测外部行为（喂入构造输入、断言结构化输出），不测实现细节。覆盖：schema 校验规则、decision_engine
全部决策场景（改善/退化/交换率/底线/单seed/证伪/终止/**回滚**）、策略优先级链、审批矩阵、preflight 路径/符号/契约拒绝、
registry lineage/无改善判定/TSV 导出、runner 命令构造与异常分类、context_builder 最小字段、metric_parser 解析、
**rollback 执行器（git 撤销 + 记账）**、**learn 经验触发矩阵/同 seed 判定/匹配检索**、blacklist。
另有 `test_pipeline.py` **全流程集成测试**（无 GPU，fake 训练）：保持路径（→learn 记录）与回滚路径（→git 撤销）各一条。

dyq 分支新增：
- `tests/test_phase_system.py` — PhaseManager 阶段切换 / 权限矩阵 / Exit Gate / Reopen
- `tests/test_search_table.py` — 特征表构建 / 阶段过滤 / HPO 搜索空间
- `tests/test_mechanism_diagnosis.py` — 诊断门 / 机制记忆 / 三阶段定位 / 训练动力学分类 / 损失贡献分析

---

## 当前状态

- ✅ **Phase 0**（骨架 + 守卫层 M1–M9）与 **Phase 1**（执行层 M8/M10 + Skills M11）已实现，`pytest` 全绿
- ✅ **M12 rollback + M13 learn** 已实现并纳入测试；`/loop-start` 已注册（`.claude/commands/`）；skills 已补 frontmatter
- ✅ **归因闭环**（PRD `attribution-iteration-loop` M1–M7）全量落地：证据信封 → 确定性归因 → REVISION_PACKAGE 对策 → 知识沉淀 → 归因呈现
- ✅ 对真实 `codes/lithobench-main` 跑通端到端集成冒烟（preflight 8 项检查 PASS、命令构造、决策判定、中断恢复）
- ✅ **dyq 分支**：Phase System（P0–P5 两级状态机）+ M7 机制诊断系统 + 多种子配对确认 +
  负面经验沉淀 + SL_ILT 宪法/策略切换，已全部落地并有配套测试（详见 `DYQ_BRANCH_IMPROVEMENTS.md`）
- ⏳ **待运行时验证**（需 GPU / 真实训练，见 `TODO.md`）：真实 5 轮闭环、`/loop-start` kickoff 交互验证、
  Spec §33 验收（权限/恢复/上下文遗忘/决策测试）、首份 `reports/EXP-XXXX.md`

## 更新日志

### V0.5（2026-08-12，dyq 分支）

**Phase System（M4 两级状态机）+ M7 机制诊断 + 多种子确认 + SL_ILT 领域切换。**
逐项改动清单见 [`DYQ_BRANCH_IMPROVEMENTS.md`](DYQ_BRANCH_IMPROVEMENTS.md)。

- **Phase System**：`phase_manager` / `search_table` / `hpo_adapter` + `state/research_plan.yaml`
  （P0–P5 六阶段计划、24 个历史实验迁移）；preflight 首道 phase_policy 门；
  context_builder 阶段上下文确定性过滤
- **M7 机制诊断**：`diagnostic_gate` / `mechanism_memory` / `stage_analyzer` /
  `training_dynamics_analyzer` / `loss_contribution_analyzer` / `training_telemetry` +
  `memory/diagnostic_playbook.yaml`（9 类症状→诊断流程）；SKILL 强制 8 步诊断协议；
  决策引擎机制闸门（`REVISE_DIAGNOSIS` / `REQUEST_DIAGNOSTIC_RUN`）
- **多种子确认**：`BestRunV2` 三级置信度 + `paired_seed_comparison` per-seed 配对比较 +
  `should_require_confirmation` 复验判定
- **负面经验**：REJECT（指标有效）记录为 negative evidence；outcome 六分类
  （positive/negative/neutral/invalid/resource_failure/inconclusive）
- **SL_ILT 领域切换**：宪法三层保护（评测契约 MetalSet-only + 冻结 `ilt/` 物理 + 符号保护）
  整体改写为 SL_ILT 部署形态；模型变体与可调旋钮同步更新
- **僵尸代码清理**：删除误提交会话日志（`sesion-20260812.txt`）、5 个 `.upstream` 合并备份、
  7 个被 M7 取代的一次性分析脚本；`state/.server_config.json` 停止 git 跟踪（含凭据）

### V0.4（2026-08-08）

PRD `attribution-iteration-loop` 归因闭环全量落地（M1–M7）。**测试 389 全绿、ruff 干净。**

**证据信封 + 确定性归因（M1+M2）**
- `metric_parser` 同时捕获每 epoch 聚合评估行 + 完整 train-loss 曲线；`evidence.py` 组装
  `memory/evidence/<exp>.json` 信封并 registry 登记（**缺字段=信号**）
- `diagnosis_engine.diagnose()` 纯函数按 Q18 判定表分类 5 类失败模式
  （INSUFFICIENT_EVIDENCE / OVERFITTING / PATTERN_REGRESSION / SEED_NOISE / UNKNOWN），单标签 dominant

**决策介入 + 对策闭环（M3+M4+M5）**
- `decision_engine.evaluate()` 加 diagnosis/attribution_rounds 入参：主指标退化不再直接舍弃，按失败模式路由——
  OVERFITTING/PATTERN_REGRESSION → `REVISION_PACKAGE` 对策包、SEED_NOISE → 补 seed 确认（不耗预算）、
  INSUFFICIENT_EVIDENCE → 转人工、预算耗尽 → 方向舍弃
- `state_manager` 归因预算（≤3 轮、按方向独立）；REVISION_PACKAGE 晋级 Best 加 `_beats` 守卫
- `preflight` diagnosability 契约（每 epoch 评估 + best checkpoint）+ `instrumenter.py` AST 静态注入（语义等价）
- REVISION_PACKAGE 生命周期：`rollback_dispatcher` 把 `next_experiment` 透传进 `active_run.json`，
  下一轮 FORM_HYPOTHESIS 读取——E1 失败 → 归因 → E2 对策包 → 收敛或耗尽舍弃

**知识沉淀（M6）**
- `learn()` 三字段落库（failure_mode / root_direction / pattern）+ 预算耗尽负面经验带"对策+效果"
- `match_experience` 升级为 failure_mode 主键结构化检索（最优对策第一）；CLI 加 `--failure-mode`

**归因呈现（M7）**
- `CHANGE_REPORT` 归因回填（failure_mode / root_direction / 人类可读一行归因摘要）
- `report_channel.risk_level` 归因风险分级：REVISION_PACKAGE=low（L2 自动放行不停 loop）、
  预算耗尽/证据不足=high（送达用户）
- 修复 `test_m3_integration` 裸改模块级 `default_queue_file` 的测试隔离缺陷（改 `monkeypatch.setattr`）

### V0.3（2026-08-08）

PRD `rollback-dispatch-autonomous-loop` 全量落地（M1–M4）+ 两项运行时定案。**测试 257 全绿、ruff 干净。**

**回滚调度层（M1+M2）**
- `RollbackDispatcher`：五类触发源（decision_engine / preflight / runner / reviewer / watchdog）统一入口，
  `from_state` 从 `active_run.json` 自动推断，消除调用方硬编码
- worktree / in-place 双模式回滚 + `WorktreeManager` 物理 teardown；失败自动重试（默认 3 次）
  → 耗尽转人工 `ROLLBACK_EXHAUSTED`（registry 状态 + recovery_action 暂停 loop）
- watchdog `RESTART_EXHAUSTED` 已接线 → `dispatch(source="watchdog")`

**修改报告 + 报告通道（M3）**
- `ChangeReport`：每轮改动追加 `CHANGE_REPORT.jsonl`（append-only），决策后回填结果；
  人类可读视图 `CHANGE_REPORT.md`（唯一报告位置）
- `ReportChannel`：高风险结论（ROLLBACK / ROLLBACK_EXHAUSTED / REQUEST_HUMAN_REVIEW / STOP_*）入待通知队列
- loop_harness 全流程接线：`record_commit` → `backfill_result` → `write_markdown` → 高风险入队

**知识沉淀修复（M4）**
- `learn()` 触发矩阵收敛：只记 `KEEP_AS_BEST / KEEP_AS_CANDIDATE / RUN_CONFIRMATION(同 seed) / ROLLBACK`，
  **排除 `REJECT / REQUEST_HUMAN_REVIEW`**（防污染 match_experience 检索）
- `decision_engine` 重排：主指标明显恶化 → `ROLLBACK` 先于证伪 `REJECT` 短路（证伪 + 恶化也回滚）

**运行时定案**
- **watchdog 默认停滞阈值 1h → 30min**（`DEFAULT_INTERVAL_H=0.5` 统一常量 + 调度脚本 `IntervalMinutes=30`）
- **训练启动规则**：长时间训练一律 `Runner.launch_detached`（后台 + 持久化 restart_spec + watchdog 定时跟踪），
  禁用阻塞式 `Runner.run` 前台等待
- **启动前守卫 `launch_guard`**：每次 `launch_detached` 在 Popen 前自动清理上一轮遗留进程
  （restart_spec / active_run 记录的 pid 存活则 `kill_process_tree` + alive 复验 + 审计）+ GPU 显存占用检查
  （> 6144MB 且无已知进程 → `GPU_WARN` 警告，不阻断启动），`guard=False` 可禁用

## 文档索引

| 文档 | 内容 |
|---|---|
| [PRD.md](PRD.md) | 实现规范（决策日志 / 模块接口 / Schema / 构建顺序 / 参考代码映射） |
| [TODO.md](TODO.md) | 任务清单与完成状态 |
| [CLAUDE.md](CLAUDE.md) | Claude Code 入口索引（必读文件/禁止目录/状态文件/skills/压缩重读集） |
| [DYQ_BRANCH_IMPROVEMENTS.md](DYQ_BRANCH_IMPROVEMENTS.md) | dyq 分支相对 main 的逐项改动说明（含僵尸代码清理记录） |
| [Loop_Engineering_Specification_v1.0.md](../../codes/Loop_Engineering_Specification_v1.0.md) | 权威需求 |
