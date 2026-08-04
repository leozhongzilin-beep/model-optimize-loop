# model-optimize-loop

**Loop Engineering for AI Research** —— 一个让 AI 在明确目标、科研约束与资源预算下**持续自主迭代优化模型**的研究工程框架。

首个验证场景：**AI-ILT**（在 `D:\codesforOpenCode\codes\lithobench-main` 上持续优化 ILT 模型的 EPE）。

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
| M2 policy_engine | `orchestration/policy_engine.py` | 8 层策略合并（Constitution>Human>比赛>Global>Domain>Goal>Experiment>Agent）→ PermissionEnvelope |
| M3 approval_gate | `orchestration/approval_gate.py` | L0–L5 风险→审批矩阵；L5 硬拒 |
| M4 preflight | `orchestration/preflight.py` | 训练前确定性守卫（路径/符号/契约/manifest/smoke） |
| M5 decision_engine | `orchestration/decision_engine.py` | **纯函数决策核心**（本框架最核心） |
| M6 registry | `orchestration/registry.py` | SQLite 五表 + events.jsonl 审计 + results.tsv 导出 |
| M7 state_manager | `orchestration/state_manager.py` | 状态机 + `active_run.json` 断点恢复 |
| M8 runner | `orchestration/runner.py` | local/ssh 双后端、异常分类、资源采样、scp |
| M9 context_builder | `orchestration/context_builder.py` | 每轮最小上下文包 → `state/context_bundle.md` |
| M10 domain adapter | `domain_adapters/ai_ilt/` | 命令构造 / 指标解析 / 误差分析 / 领域策略 |
| M11 skills | `skills/` | kickoff / experiment / reviewer / memory / reporting 五角色 |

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
│                      # registry / state_manager / context_builder / runner / _common
├── skills/            # kickoff/ experiment/ reviewer/ memory/ reporting/（各含 SKILL.md）
├── domain_adapters/ai_ilt/   # adapter.py, metric_parser.py, error_analyzer.py, policy.yaml
├── memory/            # semantic/（稳定知识） episodic/（每实验摘要）
├── state/             # research_goal.json, research_state.json, active_run.json, context_bundle.md
├── registry/          # experiments.db, events.jsonl, results.tsv
├── templates/         # experiment_report.md, experiment_summary.md
├── workspaces/        # 代码级实验 worktree 挂载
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
D:\codesforOpenCode\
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

112 tests 全绿即部署成功。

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

`skills/kickoff/SKILL.md` 会**主动逐问收集**（一次一问、带默认值）：目标、主/次指标、交换率、预算、
Baseline、冻结范围、审批模式、执行后端、停止条件。校验后写入 `state/research_goal.json`，
输出"loop 启动包"（goal + 生效 envelope），移交 Experiment Skill。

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
```

---

## 决策语义（M5 decision_engine）

接受为 run ⇔ **硬约束全过** 且（**主指标改善 ≥ min_improvement** 且次指标各自 ≤ standalone 上限）
**或**（某条 **trade_rule** 被触发且其 allowance 覆盖所有劣化指标）。

- 交换率按**逐指标分别上限**判定（非加权总劣化）
- `primary_floor` 绝对底线，任何 trade_rule 不得豁免
- 被 trade_rule 接受但主指标退化 → `KEEP_AS_CANDIDATE`（入 Pareto front，不顶 Best）
- 单 seed 结构改动 → `RUN_CONFIRMATION`（多 seed 复验）；L3+ 晋级 → 独立只读审查
- 决策类型：`KEEP_AS_BEST / KEEP_AS_CANDIDATE / REJECT / ROLLBACK / RUN_CONFIRMATION /
  RUN_ABLATION / CONTINUE_SEARCH / REVISE_HYPOTHESIS / STOP_TARGET_REACHED /
  STOP_BUDGET_EXHAUSTED / REQUEST_HUMAN_REVIEW`

终止条件：目标达成 / 迭代上限 / GPU 预算 / 连续 N 轮无改善 / 风险升高 / 人工停止 / 无新可验证假设。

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

## 领域适配（ai_ilt）

`domain_adapters/ai_ilt/` 基于 `codes/lithobench-main` 的**实际**入口构建（PRD §5.3）：

- **adapter.py**：`lithobench/train.py` / `test.py` 命令构造（`-m/-a/-i/-t/-o/-s/-n/-b/-j/-p/-l/--shots/--no-finetune`）+ 参数白名单校验
- **metric_parser.py**：解析 `[Initialized]: L2 …; PVBand …; EPE …; Runtime …s` 控制台输出 → 标准化指标
  （该领域仓 `model.py::evaluate()` 仅打印、无 `reporting.py`/`reproducibility.py`，故基于实际输出解析）
- **error_analyzer.py**：worst-case / corner / dense / isolated / line-end 分类 + 分组指标
- **policy.yaml**：领域默认指标策略、trade_rules、模型变体、可调参数白名单

**关键约定**：L2/PVB 必须 LithoBench 标准（0.5 二值化 ×255 + `torch.norm(p=2)`）；评测契约 hash 变化即实验无效。

---

## 测试

```powershell
pytest          # 112 tests 全绿（M1–M10，黑盒接口测试）
```

只测外部行为（喂入构造输入、断言结构化输出），不测实现细节。覆盖：schema 校验规则、decision_engine
全部决策场景（改善/退化/交换率/底线/单seed/证伪/终止）、策略优先级链、审批矩阵、preflight 路径/符号/契约拒绝、
registry lineage/无改善判定/TSV 导出、runner 命令构造与异常分类、context_builder 最小字段、metric_parser 解析。

---

## 当前状态

- ✅ **Phase 0**（骨架 + 守卫层 M1–M9）与 **Phase 1**（执行层 M8/M10 + Skills M11）已实现，`pytest` 全绿
- ✅ 对真实 `codes/lithobench-main` 跑通端到端集成冒烟（preflight 8 项检查 PASS、命令构造、决策判定）
- ⏳ **待运行时验证**（需 GPU / 真实训练，见 `TODO.md`）：真实 5 轮闭环、`/loop-start` kickoff 交互验证、
  Spec §33 验收（权限/恢复/上下文遗忘/决策测试）、首份 `reports/EXP-XXXX.md`

## 文档索引

| 文档 | 内容 |
|---|---|
| [PRD.md](PRD.md) | 实现规范（决策日志 / 模块接口 / Schema / 构建顺序 / 参考代码映射） |
| [TODO.md](TODO.md) | 任务清单与完成状态 |
| [CLAUDE.md](CLAUDE.md) | Claude Code 入口索引（必读文件/禁止目录/状态文件/skills/压缩重读集） |
| [Loop_Engineering_Specification_v1.0.md](../../codes/Loop_Engineering_Specification_v1.0.md) | 权威需求 |
