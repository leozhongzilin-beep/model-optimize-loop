# Loop Engineering Specification v1.0

**文档类型：** Software Design Specification / Research Engineering Specification  
**项目名称：** Loop Engineering for AI Research  
**首个验证场景：** AI-ILT（AI-based Inverse Lithography Technology）  
**参赛方向：** GOAI 世界人工智能开源大赛，赛道三：前沿探索 AI for Research  
**版本：** v1.0  
**状态：** Team Review Draft  
**目标读者：** 项目负责人、算法工程师、科研人员、平台工程师、Claude Code / Coding Agent  
**规范级别：** 本文档中的 “MUST / 必须” 表示强制要求；“SHOULD / 应当” 表示推荐要求；“MAY / 可以” 表示可选能力。

---

## 0. 文档目的

本文档定义 Loop Engineering for AI Research 系统的总体技术方案、模块边界、运行流程、数据结构、权限模型、Agent 行为规范、MCP 工具接口、实验迭代机制、记忆系统、审查系统、异常恢复机制和阶段性交付标准。

本文档不是产品宣传材料，也不是论文概念稿。其目标是使任意新加入的团队成员在阅读后能够：

1. 理解系统解决的问题与边界；
2. 理解为什么采用“单一 Claude Code 执行窗口 + Policy/Skill 切换”；
3. 按照统一目录和接口开始开发；
4. 避免破坏评测公平性、实验可复现性和科研可信度；
5. 能够复现实验、审查实验、回滚实验并继续自动迭代；
6. 将 AI-ILT 作为第一个场景实现，同时保留向其他 AI for Research 场景扩展的能力。

---

# 1. 项目背景与问题定义

## 1.1 比赛背景

项目面向 GOAI 世界人工智能开源大赛“赛道三：前沿探索 AI for Research”。该赛道关注人工智能在科学研究和前沿工程领域中的应用，包括但不限于新材料、生物医药、航空航天、深海科技和 AI4Science。

本项目选择 AI-ILT 作为首个验证场景。AI-ILT 同时具备以下特征：

- 训练与评测流程复杂；
- 模型、损失函数、数据增强、后处理和超参数均会显著影响结果；
- 需要反复运行长时间实验；
- 包含 L2、PVB、EPE、运行时间、显存等多目标评价；
- 大量科研经验隐含在实验者的人工判断中；
- 实验过程、失败原因和有效改动通常没有结构化沉淀；
- 从实验结果到消融设计、图表生成和论文写作存在大量重复工作。

因此，AI-ILT 是验证“面向科研的长期自主迭代 Agent”的合适场景，但系统架构不得与 ILT 强绑定。

## 1.2 当前科研开发流程的主要问题

传统 AI 科研开发通常遵循：

```text
阅读论文
→ 选择 Baseline
→ 修改代码
→ 配置实验
→ 启动训练
→ 监控日志
→ 执行评测
→ 分析失败原因
→ 修改模型或策略
→ 再次训练
→ 保存结果
→ 设计消融
→ 整理论文材料
```

该流程存在五类核心问题。

### 1.2.1 人工操作密集

研究人员需要重复执行配置修改、命令运行、日志检查、结果复制、图表整理、表格填写和实验命名等低创造性工作。

### 1.2.2 科研决策依赖个人经验

“下一轮应该改什么”通常依赖研究者对收敛曲线、误差分布、模型结构、资源限制和已有实验的综合判断。该经验难以编码、复用和传递。

### 1.2.3 长期上下文易丢失

普通对话式 AI 和 Coding Agent 在多轮迭代中容易遗忘早期限制，包括：

- 哪些模块禁止修改；
- 哪个指标是主目标；
- 当前最佳结果来自哪个版本；
- 哪些方案已经失败；
- 为什么上一轮做出某个决策；
- 哪些结果具备论文价值；
- 哪些实验必须补做。

### 1.2.4 科研规范难以保证

Agent 若可修改全部代码，可能无意中改变测试集、评测脚本、随机种子、数据预处理或指标实现，从而产生“性能提升”但失去可比性。

### 1.2.5 实验知识无法累积

代码提交记录、聊天记录和零散表格无法形成可检索的科研记忆。系统需要知道的不只是“做过什么”，还包括：

- 在什么条件下做；
- 为什么做；
- 结果是否显著；
- 是否可复现；
- 对什么类型样本有效；
- 是否值得保留；
- 下一次遇到类似问题时是否应优先采用。

---

# 2. 项目目标、范围与成功标准

## 2.1 项目愿景

构建一个以 **Loop Engineering** 为核心方法论的 AI Research Engineering Framework，使 AI 能够在明确目标、科研约束和资源预算下，持续执行：

```text
Observe → Diagnose → Plan → Execute → Evaluate → Review → Learn
```

并在多轮实验中保持：

- 目标一致性；
- 约束一致性；
- 实验可追踪性；
- 代码可回滚性；
- 结果可复现性；
- 知识可累积性。

## 2.2 v1.0 核心目标

v1.0 聚焦 Experiment Agent，必须实现：

1. 接收一个结构化科研目标；
2. 读取项目宪法、冻结模块和当前研究状态；
3. 自动制定单轮或多轮实验计划；
4. 在隔离工作区中修改允许修改的代码；
5. 通过 MCP 或受控命令运行训练与评测；
6. 自动监控训练、资源和异常；
7. 生成结构化实验记录；
8. 比较当前实验与 Baseline / Best Run；
9. 诊断主要问题并提出下一轮假设；
10. 通过 Policy Engine 判断是否继续、回滚、保留或终止；
11. 对代码差异和科研规范执行自动审查；
12. 将有效经验写入持久化记忆；
13. 在上下文压缩后继续下一轮而不遗忘关键约束；
14. 输出可供团队阅读的实验报告和比赛 Demo 记录。

## 2.3 非目标

v1.0 不承诺：

- 完全替代科研人员；
- 自动提出具有理论保证的全新科学发现；
- 无监督地修改测试集或指标；
- 自动发表论文；
- 直接支持所有科研领域；
- 在没有资源预算限制的情况下无限迭代；
- 通过隐藏修改 Benchmark 获得更高性能；
- 允许 Agent 自行改变项目宪法。

## 2.4 成功标准

v1.0 至少应满足以下验收条件：

| 类别 | 成功标准 |
|---|---|
| 自动化 | 能连续完成不少于 5 轮“修改—训练—评测—分析—决策” |
| 可控性 | 禁止文件发生修改时，系统在训练前自动拒绝 |
| 可恢复性 | 任意失败实验均可恢复到上一稳定提交 |
| 可复现性 | 任一保留实验具备完整 config、commit、环境、seed 和结果 |
| 记忆 | 新一轮无需加载完整历史聊天即可读取关键约束和最近实验 |
| 评价 | 自动输出主指标、次指标、资源指标和误差案例 |
| 审计 | 可回答“谁/什么 Agent 在何时基于什么原因改了哪些文件” |
| Demo | 可展示从科研目标到多轮性能优化的完整闭环 |

---

# 3. Loop Engineering 定义

## 3.1 核心定义

Loop Engineering 是一种面向长期目标的 Agent 工程方法。它将复杂任务从“一次性生成答案”转化为一个受约束、可观察、可审查、可恢复和可学习的持续迭代系统。

其核心不是“让大模型多运行几次”，而是将以下内容显式工程化：

- 目标；
- 状态；
- 约束；
- 工具；
- 证据；
- 决策；
- 审查；
- 记忆；
- 终止条件。

## 3.2 与对话式 AI 的区别

| 维度 | 对话式 AI | 普通 Coding Agent | Loop Engineering |
|---|---|---|---|
| 基本单位 | 单次回复 | 单个开发任务 | 长期科研循环 |
| 目标 | 回答问题 | 完成代码改动 | 持续逼近科研目标 |
| 状态 | 主要依赖上下文 | 部分依赖仓库 | 外部持久化状态 |
| 约束 | Prompt 约束 | 项目说明 | Policy + Guard + Review |
| 记忆 | 对话历史 | 代码和聊天 | 分层科研记忆 |
| 执行 | 通常不执行 | 可执行命令 | 受控工具执行 |
| 验证 | 用户判断 | 测试 | 训练、评测、对照、审查 |
| 回滚 | 无 | Git 可选 | 强制 Git 生命周期 |
| 终止 | 回答结束 | 任务完成 | 指标、预算、风险共同决定 |
| 学习 | 通常不沉淀 | 代码被保留 | 经验进入知识库 |

## 3.3 与 AutoML 的区别

AutoML 通常在预定义搜索空间中优化超参数或结构。Loop Engineering 除了参数搜索，还允许：

- 阅读代码；
- 修改网络实现；
- 修改损失函数；
- 添加监控；
- 修复训练错误；
- 分析错误样本；
- 形成实验假设；
- 设计后续验证；
- 管理科研规范；
- 输出可解释的决策记录。

AutoML 可以作为 Loop Engineering 的一个工具，但不是本项目的完整形态。

---

# 4. 总体架构

## 4.1 设计原则

系统遵循以下原则：

1. **Single Executor**：Claude Code 是唯一拥有代码编辑与工具编排能力的执行窗口。
2. **Policy Driven**：权限、目标、预算和停止条件不依赖临时聊天。
3. **External State**：关键状态必须写入文件或数据库。
4. **Immutable Evaluation**：测试集、评测指标和 Benchmark 默认不可修改。
5. **Workspace Isolation**：每个实验在独立分支或 worktree 中执行。
6. **Review Before Trust**：任何结果进入 Best Run 或主分支前必须审查。
7. **Evidence First**：诊断和决策必须引用日志、指标或代码差异。
8. **Context Compression**：不加载完整历史，只加载必要摘要与检索结果。
9. **Human Override**：关键风险操作必须支持人工否决。
10. **Domain Adapter**：ILT 特定逻辑通过适配器实现，不污染通用核心。

## 4.2 逻辑架构

```text
User / Researcher
        │
        ▼
Goal Intake & Research Planner
        │
        ▼
Research Policy Engine
        │
        ├── Constitution
        ├── Editable / Immutable Scope
        ├── Metric Priorities
        ├── Budget & Stop Policy
        └── Approval Policy
        │
        ▼
Claude Code（唯一执行窗口）
        │
        ├── Planner Skill
        ├── Experiment Skill
        ├── Reviewer Skill
        ├── Memory Skill
        └── Reporting Skill
        │
        ▼
MCP / Controlled Tool Layer
        ├── Filesystem
        ├── Git
        ├── Shell / Python
        ├── Training Runner
        ├── Evaluation Runner
        ├── GPU Monitor
        ├── Artifact Store
        └── Search / Retrieval
        │
        ▼
Workspace + Experiment Registry + Memory Store
```

## 4.3 “多 Agent”的实现方式

本系统中的 Planner Agent、Experiment Agent、Reviewer Agent、Memory Agent，不要求分别启动独立 LLM 实例。

它们定义为：

```text
Agent Role = Role Prompt + Policy Slice + Memory View + Tool Permission + Output Schema
```

例如 Experiment Agent 是：

```text
experiment_agent =
  experiment_skill.md
  + current_experiment_policy.yaml
  + research_state.json
  + retrieved_experiment_memory.json
  + training/evaluation MCP permissions
```

Claude Code 在同一个执行窗口中切换角色，但每个角色拥有不同的输入、权限和输出格式。

这样可以降低：

- 多 Agent 间状态不同步；
- 互相误解；
- 重复 Token 消耗；
- 责任不清；
- 多个 Agent 同时修改文件导致的冲突。

## 4.4 何时引入独立 Agent

以下情况可以使用独立模型或进程：

- Reviewer 必须与执行者隔离；
- 需要并行文献检索；
- 需要低成本模型做日志摘要；
- 需要独立安全审查；
- 需要对同一实验计划做多候选评审。

即便如此，所有独立 Agent 的输出必须通过中央状态机进入 Claude Code 执行窗口，不允许多个执行者同时写入同一工作区。

---

# 5. 仓库与目录规范

建议目录如下：

```text
loop-engineering/
├── README.md
├── CLAUDE.md
├── pyproject.toml
├── constitution/
│   ├── constitution.md
│   ├── immutable_paths.yaml
│   ├── protected_symbols.yaml
│   ├── evaluation_contract.yaml
│   └── reproducibility_rules.yaml
├── policies/
│   ├── global_policy.yaml
│   ├── experiment_policy.yaml
│   ├── resource_policy.yaml
│   ├── stop_policy.yaml
│   ├── approval_policy.yaml
│   └── domain/
│       └── ai_ilt.yaml
├── skills/
│   ├── planner/
│   │   └── SKILL.md
│   ├── experiment/
│   │   └── SKILL.md
│   ├── reviewer/
│   │   └── SKILL.md
│   ├── memory/
│   │   └── SKILL.md
│   └── reporting/
│       └── SKILL.md
├── schemas/
│   ├── research_goal.schema.json
│   ├── experiment_plan.schema.json
│   ├── experiment_record.schema.json
│   ├── diagnosis.schema.json
│   ├── decision.schema.json
│   └── research_state.schema.json
├── orchestration/
│   ├── state_machine.py
│   ├── policy_engine.py
│   ├── context_builder.py
│   ├── experiment_scheduler.py
│   └── approval_gate.py
├── mcp_servers/
│   ├── filesystem_server/
│   ├── git_server/
│   ├── training_server/
│   ├── evaluation_server/
│   ├── gpu_server/
│   └── artifact_server/
├── memory/
│   ├── long_term/
│   ├── episodic/
│   ├── semantic/
│   ├── summaries/
│   └── indexes/
├── state/
│   ├── research_state.json
│   ├── active_run.json
│   └── lock.json
├── registry/
│   ├── experiments.db
│   ├── artifacts.db
│   └── model_registry.json
├── templates/
│   ├── experiment_config.yaml
│   ├── experiment_report.md
│   └── ablation_plan.yaml
├── workspaces/
├── reports/
├── logs/
├── tests/
└── domain_adapters/
    └── ai_ilt/
        ├── adapter.py
        ├── metric_parser.py
        ├── error_analyzer.py
        └── policy.yaml
```

## 5.1 CLAUDE.md 的职责

`CLAUDE.md` 仅作为入口索引，不应承载全部规则。它必须包含：

- 项目目的；
- 启动时必须读取的文件；
- 禁止直接修改的目录；
- 状态文件位置；
- 当前可用 Skills；
- 任何实验开始前必须调用的审查命令；
- 任何上下文压缩后必须重新读取的最小文件集。

建议内容：

```text
At the beginning of every task:
1. Read constitution/constitution.md.
2. Read state/research_state.json.
3. Read policies/global_policy.yaml.
4. Load only the Skill required by current state.
5. Never modify protected files.
6. Never trust an experiment until reviewer checks pass.
```

---

# 6. Research Constitution

## 6.1 宪法定位

Research Constitution 是系统最高优先级的项目规则。任何 Prompt、Skill、用户临时命令和 Agent 计划都不得覆盖 Constitution。

Constitution 只能由授权的人类维护者修改。修改后必须：

- 创建专用 Git commit；
- 更新版本号；
- 说明修改原因；
- 重新运行 Constitution tests；
- 对已有实验兼容性进行评估。

## 6.2 不可变模块

AI-ILT 默认不可变模块包括：

- 测试集及其文件列表；
- Ground Truth；
- Benchmark 输入；
- 核心评测指标定义；
- 测试阶段预处理；
- 用于官方对比的后处理；
- 测试数据划分；
- 随机种子策略；
- 官方 Baseline 结果；
- 结果聚合逻辑；
- 评测脚本的核心函数；
- 比赛要求固定的输入输出格式。

不可变不等于永远不允许变化，而是任何变化都必须走“基准版本升级流程”，不能作为普通实验的一部分。

## 6.3 可编辑模块

默认可编辑：

- 模型网络；
- KAN / CNN / Transformer 模块；
- 损失函数；
- 优化器；
- Scheduler；
- 学习率；
- Batch size；
- Epoch；
- Warmup；
- Gradient clipping；
- AMP；
- 数据增强；
- 训练采样；
- 正则化；
- Checkpoint 策略；
- 训练日志；
- 诊断工具；
- 非官方辅助指标；
- 推理优化实现，但必须证明输出语义不变。

## 6.4 保护机制

保护不能只依赖 Prompt，必须至少包含三层：

### 第一层：路径保护

`immutable_paths.yaml` 示例：

```yaml
version: 1
deny_write:
  - data/test/**
  - evaluation/core_metrics.py
  - evaluation/official_runner.py
  - benchmark/**
  - constitution/**
allow_read:
  - "**"
```

### 第二层：符号保护

某些文件可以修改，但关键函数不能修改：

```yaml
protected_symbols:
  - file: dataset/split.py
    symbols:
      - get_official_test_split
  - file: evaluation/metrics.py
    symbols:
      - compute_epe
      - compute_pvb
```

Reviewer 对 AST 或函数哈希进行检查。

### 第三层：行为契约

即便文件未变化，也必须检查：

- 测试样本数量是否一致；
- 每个样本 ID 是否一致；
- 指标输入范围是否一致；
- Ground Truth 哈希是否一致；
- Baseline 评测能否得到预期结果。

## 6.5 Constitution Manifest

每轮实验必须记录：

```json
{
  "constitution_version": "1.0.0",
  "immutable_manifest_hash": "sha256:...",
  "evaluation_contract_hash": "sha256:...",
  "dataset_manifest_hash": "sha256:..."
}
```

如果哈希变化，实验自动标记为 `INVALID_BY_CONSTITUTION_DRIFT`。

---

# 7. Research Goal 与实验策略

## 7.1 Research Goal Schema

```json
{
  "goal_id": "GOAL-ILT-001",
  "title": "降低 AI-ILT 模型 EPE",
  "domain": "ai_ilt",
  "primary_metric": {
    "name": "EPE",
    "direction": "minimize",
    "target": 5.0
  },
  "secondary_metrics": [
    {"name": "L2", "direction": "minimize"},
    {"name": "PVB", "direction": "minimize"},
    {"name": "runtime_ms", "direction": "minimize"}
  ],
  "constraints": {
    "max_iterations": 20,
    "max_gpu_hours": 120,
    "max_single_run_hours": 12,
    "max_memory_gb": 24
  },
  "frozen_scope": "constitution/immutable_paths.yaml",
  "approval_mode": "risk_based",
  "created_by": "human",
  "status": "ACTIVE"
}
```

## 7.2 指标优先级

禁止只看单一指标。Policy 必须定义：

- 主指标；
- 次指标；
- 硬约束；
- 可接受退化范围；
- Pareto 判断方式。

示例：

```yaml
metric_policy:
  primary:
    name: EPE
    direction: minimize
    min_improvement: 0.2
  secondary:
    - name: L2
      max_relative_regression: 0.03
    - name: PVB
      max_relative_regression: 0.05
  hard_constraints:
    - name: runtime_ms
      max: 30
    - name: peak_memory_gb
      max: 22
```

## 7.3 实验类型

系统必须区分：

- `BASELINE_REPRODUCTION`
- `HYPERPARAMETER_SEARCH`
- `ARCHITECTURE_CHANGE`
- `LOSS_CHANGE`
- `TRAINING_STRATEGY_CHANGE`
- `BUG_FIX`
- `RESOURCE_OPTIMIZATION`
- `ABLATION`
- `REPRODUCIBILITY_CHECK`
- `CONFIRMATION_RUN`

不同类型具有不同审批和重复次数要求。

---

# 8. Experiment Agent 详细设计

## 8.1 定位

Experiment Agent 是一个受 Research Constitution 约束的 Autonomous AI Research Engineer。它不只是运行训练，而是负责：

```text
理解目标
→ 读取证据
→ 形成假设
→ 设计最小可验证实验
→ 修改代码
→ 运行与监控
→ 评测
→ 分析结果
→ 审查可信度
→ 决定保留、回滚或继续
→ 写入记忆
```

## 8.2 子模块

Experiment Agent 由以下逻辑子模块构成：

1. Goal Interpreter
2. Baseline Manager
3. Experiment Planner
4. Workspace Manager
5. Code Modifier
6. Preflight Validator
7. Training Runner
8. Runtime Monitor
9. Evaluation Runner
10. Result Analyzer
11. Diagnosis Engine
12. Decision Engine
13. Reviewer
14. Memory Writer
15. Report Generator

这些模块可以由同一 Claude Code 窗口分阶段执行，但每阶段必须使用结构化输入输出。

---

## 8.3 状态机

```text
IDLE
  ↓
LOAD_CONTEXT
  ↓
VALIDATE_GOAL
  ↓
SELECT_BASELINE
  ↓
FORM_HYPOTHESIS
  ↓
CREATE_PLAN
  ↓
CREATE_WORKSPACE
  ↓
APPLY_CHANGES
  ↓
PREFLIGHT_REVIEW
  ├─ REJECTED → REVISE_PLAN / ROLLBACK
  └─ PASSED
       ↓
RUN_TRAINING
  ├─ FAILED → RECOVER / DIAGNOSE_FAILURE
  └─ COMPLETED
       ↓
RUN_EVALUATION
       ↓
ANALYZE_RESULTS
       ↓
POST_RUN_REVIEW
  ├─ INVALID → ROLLBACK / MARK_INVALID
  └─ VALID
       ↓
DECIDE
  ├─ KEEP
  ├─ REJECT
  ├─ CONFIRM
  ├─ NEXT_ITERATION
  └─ STOP
       ↓
WRITE_MEMORY
       ↓
UPDATE_STATE
       ↓
IDLE / NEXT LOOP
```

## 8.4 状态持久化

每次状态转换前后都必须更新 `state/active_run.json`。系统重启后通过该文件恢复。

```json
{
  "experiment_id": "EXP-0042",
  "state": "RUN_TRAINING",
  "previous_state": "PREFLIGHT_REVIEW",
  "workspace": "workspaces/EXP-0042",
  "branch": "exp/EXP-0042",
  "pid": 18342,
  "started_at": "2026-07-30T00:00:00+08:00",
  "last_heartbeat": "2026-07-30T00:15:00+08:00",
  "recovery_action": "ATTACH_OR_MARK_INTERRUPTED"
}
```

---

# 9. 实验规划

## 9.1 假设驱动

每轮实验必须有明确假设，不允许“随便改几个参数看看”。

假设格式：

```json
{
  "observation": "验证集 EPE 在 epoch 80 后停滞，corner 类样本错误占总 EPE 的 41%",
  "diagnosis": "当前损失对局部边界和角点的惩罚不足",
  "hypothesis": "增加局部边界加权损失可降低 corner EPE，同时不会显著恶化 PVB",
  "change": "加入 corner-aware boundary loss，权重 0.1",
  "expected_outcome": {
    "EPE": "-0.3 or better",
    "PVB": "regression < 2%"
  },
  "falsification_condition": "EPE 改善 < 0.1 或 PVB 退化 > 5%"
}
```

## 9.2 最小实验原则

每轮 SHOULD 尽量只验证一个主要变量。若同时改变多个关键因素，必须标记为探索性实验，不得直接用于消融结论。

## 9.3 计划输出

`experiment_plan.json` 必须包含：

- 实验 ID；
- 父实验；
- 实验类型；
- 观察；
- 诊断；
- 假设；
- 修改文件；
- 修改范围；
- 预计资源；
- 评测指标；
- 成功条件；
- 失败条件；
- 回滚策略；
- 审批级别。

## 9.4 风险等级

| 风险 | 示例 | 是否需人工审批 |
|---|---|---|
| L0 | 修改日志、注释 | 否 |
| L1 | 修改 LR、Batch、Scheduler | 否 |
| L2 | 修改 Loss、训练策略 | 视策略而定 |
| L3 | 修改网络结构、数据增强逻辑 | 建议审批 |
| L4 | 修改数据加载、推理、评测相关 | 强制审批 |
| L5 | 触及 Constitution | 禁止由 Agent 执行 |

---

# 10. Workspace 与 Git 生命周期

## 10.1 实验隔离

每个实验必须创建独立 Git branch 和 worktree：

```text
branch: exp/EXP-0042
worktree: workspaces/EXP-0042
```

禁止直接在 main 分支运行自动修改。

## 10.2 生命周期

```text
Create branch
→ Create worktree
→ Record baseline commit
→ Apply patch
→ Run preflight
→ Commit proposed change
→ Train
→ Evaluate
→ Commit artifacts metadata
→ Review
→ Keep / Merge / Archive / Delete
```

## 10.3 Commit 规范

提交信息：

```text
[EXP-0042][LOSS_CHANGE] Add corner-aware boundary loss

Goal: Reduce corner EPE
Parent: EXP-0038
Hypothesis: Boundary weighting improves local contour accuracy
Files: losses/corner_loss.py, configs/exp0042.yaml
Constitution: 1.0.0
```

结果不得将大型 Checkpoint 直接写入 Git，应写入 Artifact Store，并在 Registry 中保存 URI 和哈希。

## 10.4 回滚

出现以下情况必须自动回滚：

- 修改了不可变文件；
- 评测契约哈希变化；
- 训练代码无法通过 smoke test；
- 输出格式变化；
- 结果不可解析；
- 资源超预算；
- Reviewer 判定实验无效；
- Agent 无法解释变更目的。

---

# 11. Preflight Validator

训练前必须执行：

1. `git diff --name-only` 路径检查；
2. 受保护符号哈希检查；
3. Constitution manifest 检查；
4. 配置 Schema 检查；
5. 数据集 manifest 检查；
6. 单元测试；
7. 训练 smoke test；
8. 评测 smoke test；
9. 显存预估；
10. 输出目录写权限检查；
11. 随机种子记录；
12. 环境快照。

Preflight 输出：

```json
{
  "status": "PASSED",
  "checks": [
    {"name": "immutable_paths", "status": "PASS"},
    {"name": "protected_symbols", "status": "PASS"},
    {"name": "config_schema", "status": "PASS"},
    {"name": "smoke_train", "status": "PASS"}
  ],
  "warnings": [],
  "approved_to_run": true
}
```

---

# 12. Training Runner 与监控

## 12.1 训练启动

Training MCP 接收结构化参数，而不是任意 Shell 字符串：

```json
{
  "workspace": "workspaces/EXP-0042",
  "entrypoint": "train.py",
  "config": "configs/exp0042.yaml",
  "environment": "ai-ilt-cu128",
  "resource_limits": {
    "gpu_count": 1,
    "max_gpu_memory_gb": 22,
    "timeout_seconds": 43200
  }
}
```

## 12.2 实时监控指标

至少记录：

- train loss；
- validation loss；
- learning rate；
- gradient norm；
- epoch / step；
- throughput；
- GPU utilization；
- GPU memory；
- CPU memory；
- wall-clock time；
- checkpoint；
- NaN / Inf；
- stderr；
- 进程心跳。

## 12.3 自动异常分类

异常分类包括：

- `CUDA_OOM`
- `NAN_LOSS`
- `GRADIENT_EXPLOSION`
- `DATA_LOADING_ERROR`
- `CHECKPOINT_CORRUPTION`
- `TIMEOUT`
- `PROCESS_CRASH`
- `DISK_FULL`
- `METRIC_PARSE_FAILURE`
- `UNKNOWN_FAILURE`

## 12.4 自动恢复策略

| 异常 | 自动动作 |
|---|---|
| CUDA OOM | 降低 batch 或启用 gradient accumulation；不得静默改变有效 batch |
| NaN Loss | 停止；检查 LR、AMP、loss 数值稳定性 |
| Gradient Explosion | 建议 clipping；保留证据 |
| Timeout | 保存最后 checkpoint；标记预算超限 |
| Data Error | 不允许跳过测试样本；训练样本跳过需记录 |
| Disk Full | 清理临时缓存，不删除注册的 artifact |
| Unknown Failure | 保存日志，进入人工审查 |

任何自动修复都必须产生新的子实验 ID，不得覆盖原实验记录。

---

# 13. Evaluation Runner

## 13.1 评测隔离

Evaluation Runner 使用只读 Benchmark 容器或受保护环境。训练工作区不得覆盖其核心实现。

## 13.2 输出指标

AI-ILT 适配器至少支持：

- L2；
- PVB；
- EPE；
- Runtime；
- Peak GPU Memory；
- Parameters；
- FLOPs（若可可靠计算）；
- Worst-case samples；
- Pattern category metrics；
- 可选的 shot count 或 manufacturability 指标。

## 13.3 结果有效性

评测结果必须同时记录：

- 模型 artifact hash；
- 代码 commit；
- config hash；
- dataset hash；
- evaluator hash；
- seed；
- environment hash。

缺少任一关键字段，结果不得进入 Best Run。

---

# 14. Analyzer 与 Diagnosis Engine

## 14.1 分析层级

Analyzer 不只汇报总指标，应至少包含：

### 全局性能

- 与 Baseline 对比；
- 与 Parent Run 对比；
- 与 Best Run 对比；
- 主指标绝对变化和相对变化；
- 次指标退化情况；
- 资源消耗变化。

### 训练行为

- 收敛速度；
- 是否震荡；
- 是否过拟合；
- 是否欠拟合；
- 是否出现梯度异常；
- 最佳 epoch；
- 后期收益。

### 样本级分析

- Top-K worst samples；
- 改善最大的样本；
- 退化最大的样本；
- 按 pattern 类型分组；
- corner、dense、isolated、line-end 等区域分析。

### 变更归因

- 本轮主要修改；
- 修改与结果之间是否有合理关联；
- 是否存在多个变量混杂；
- 是否需要确认实验。

## 14.2 诊断输出 Schema

```json
{
  "experiment_id": "EXP-0042",
  "summary": "EPE 改善 0.34，主要来自 corner 样本；PVB 退化 0.8%",
  "findings": [
    {
      "type": "POSITIVE",
      "claim": "corner-aware loss 改善局部轮廓",
      "evidence": [
        "corner subset EPE: 7.2 -> 6.1",
        "overall EPE: 5.6 -> 5.26"
      ],
      "confidence": 0.82
    }
  ],
  "risks": [
    {
      "claim": "单 seed 结果可能不稳定",
      "recommended_action": "CONFIRMATION_RUN"
    }
  ],
  "next_hypotheses": [
    "尝试 loss weight 0.05 与 0.2",
    "对 dense pattern 增加独立分析"
  ]
}
```

## 14.3 禁止无证据诊断

Agent 不得仅凭常识断言“过拟合”“学习率过高”“模型容量不足”。每个诊断必须引用至少一个证据来源：

- 曲线；
- 指标；
- 梯度；
- 资源日志；
- 样本结果；
- 代码差异；
- 已有实验。

---

# 15. Decision Engine

## 15.1 决策类型

- `KEEP_AS_BEST`
- `KEEP_AS_CANDIDATE`
- `REJECT`
- `ROLLBACK`
- `RUN_CONFIRMATION`
- `RUN_ABLATION`
- `CONTINUE_SEARCH`
- `REVISE_HYPOTHESIS`
- `STOP_TARGET_REACHED`
- `STOP_BUDGET_EXHAUSTED`
- `REQUEST_HUMAN_REVIEW`

## 15.2 决策规则

### 保留为 Best Run

必须同时满足：

- 主指标达到最小改善；
- 次指标未超过退化阈值；
- Constitution 检查通过；
- 结果完整；
- 无明显数据泄漏；
- 修改可解释；
- 至少一次确认运行，或 Policy 允许单次保留为 Candidate。

### 拒绝

以下情况直接拒绝：

- 主指标无改善且无重要次指标收益；
- 改善来自评测修改；
- 资源超限；
- 结果不可复现；
- 多变量混杂且无法归因；
- 实验目标与实际改动不一致。

## 15.3 探索与利用

系统应维护实验策略：

- 早期：较高探索比例；
- 中期：围绕有效方向局部搜索；
- 后期：确认、消融、复现和资源优化。

示例：

```yaml
search_policy:
  exploration_ratio:
    early: 0.6
    middle: 0.3
    late: 0.1
  duplicate_protection: true
  require_novel_hypothesis_after_failures: 3
```

## 15.4 终止条件

满足任一条件可终止：

- 达到目标指标；
- 达到最大迭代；
- GPU 小时耗尽；
- 连续 N 轮无显著改善；
- 所有高优先级假设已验证；
- 风险升高；
- 人工停止；
- 系统无法提出非重复、可验证的新假设。

---

# 16. Policy Engine

## 16.1 职责

Policy Engine 是确定性控制层，负责：

- 合并全局、领域、目标、实验和人工临时策略；
- 解决策略冲突；
- 计算当前允许动作；
- 生成 Agent 权限；
- 判断是否需要审批；
- 判断停止条件；
- 阻止违规执行。

## 16.2 优先级

```text
Research Constitution
> Human Safety Override
> Competition / Benchmark Rules
> Global Policy
> Domain Policy
> Goal Policy
> Experiment Policy
> Agent Suggestion
```

低优先级策略不得覆盖高优先级策略。

## 16.3 决策输出

```json
{
  "action": "MODIFY_AND_RUN",
  "allowed_paths": [
    "models/**",
    "losses/**",
    "configs/**"
  ],
  "denied_paths": [
    "evaluation/**",
    "data/test/**"
  ],
  "tool_permissions": [
    "filesystem.read",
    "filesystem.write_scoped",
    "git.diff",
    "training.run",
    "evaluation.run"
  ],
  "human_approval_required": false,
  "stop_after": {
    "gpu_hours": 8,
    "iterations": 1
  }
}
```

---

# 17. MCP 工具层

## 17.1 工具设计原则

MCP 工具必须：

- 参数结构化；
- 最小权限；
- 返回可解析结果；
- 支持超时；
- 支持幂等；
- 记录调用日志；
- 不允许绕过 Policy；
- 不直接暴露任意系统权限。

## 17.2 核心 MCP

### Filesystem MCP

能力：

- 读取文件；
- 在允许路径写文件；
- 生成 patch；
- 计算 hash；
- 检查文件大小；
- 禁止访问密钥和系统目录。

### Git MCP

能力：

- status；
- diff；
- branch；
- worktree；
- commit；
- rollback；
- tag；
- merge request metadata。

禁止：

- force push；
- 删除 main；
- 重写受保护历史。

### Training MCP

能力：

- 启动训练；
- 查询状态；
- 流式读取日志；
- 停止训练；
- 保存 checkpoint；
- 返回资源统计。

### Evaluation MCP

能力：

- 在固定环境评测；
- 返回结构化指标；
- 输出样本级结果；
- 校验 evaluator hash。

### GPU MCP

能力：

- GPU 型号；
- 显存；
- 利用率；
- 温度；
- 进程；
- 资源锁。

### Artifact MCP

能力：

- 上传 checkpoint；
- 计算 hash；
- 返回 URI；
- 设置保留策略；
- 删除未注册临时 artifact。

## 17.3 工具审计

每次调用记录：

```json
{
  "timestamp": "...",
  "experiment_id": "EXP-0042",
  "role": "experiment",
  "tool": "training.run",
  "arguments_hash": "...",
  "result_status": "SUCCESS",
  "duration_ms": 1200
}
```

---

# 18. Memory Architecture

## 18.1 设计目标

Memory 用于防止 Agent 因上下文长度限制而遗忘关键事实。Memory 不是完整聊天存档，而是结构化、分层、可检索的科研状态。

## 18.2 四类记忆

### 宪法记忆

长期固定，始终加载：

- 项目目标；
- 禁止修改内容；
- 指标定义；
- Benchmark 规则；
- 审批规则。

### 语义记忆

稳定知识：

- 某类 loss 的作用；
- 项目架构；
- 数据集特征；
- 领域术语；
- 已验证的普遍经验。

### 情景记忆

每次实验：

- 做了什么；
- 为什么做；
- 得到什么；
- 是否保留；
- 失败原因；
- 下一步。

### 工作记忆

当前轮：

- 当前状态；
- 当前计划；
- 当前 workspace；
- 当前日志摘要；
- 待完成步骤。

## 18.3 Context Builder

每次进入新迭代时，只加载：

1. Constitution 摘要；
2. 当前 Research Goal；
3. 当前 Best Run；
4. 最近 3–5 个相关实验；
5. 与当前假设最相关的历史经验；
6. 当前代码结构摘要；
7. 当前资源状态；
8. 当前 Skill。

禁止默认加载全部历史聊天和全部实验报告。

## 18.4 摘要要求

每个实验摘要应控制在约 200–500 字，并包含：

- Hypothesis；
- Change；
- Result；
- Decision；
- Evidence；
- Lessons；
- Next action。

## 18.5 遗忘保护

以下内容必须以文件或数据库保存，不能只存在模型上下文：

- Immutable scope；
- Goal；
- Best Run；
- Budget；
- 当前实验状态；
- 已消耗资源；
- 失败黑名单；
- 待确认实验；
- 未完成审查。

---

# 19. Experiment Registry

建议使用 SQLite 或 PostgreSQL。

核心表：

## experiments

- experiment_id
- parent_id
- goal_id
- type
- status
- hypothesis
- branch
- commit
- workspace
- created_at
- completed_at
- constitution_version

## metrics

- experiment_id
- metric_name
- value
- split
- aggregation
- evaluator_hash

## artifacts

- artifact_id
- experiment_id
- type
- uri
- sha256
- size
- retention

## decisions

- experiment_id
- decision
- reason
- evidence
- decided_by

## resource_usage

- experiment_id
- gpu_hours
- peak_memory
- runtime
- energy_optional

---

# 20. Reviewer System

## 20.1 Reviewer 的独立性

Reviewer 不能直接信任 Experiment Agent 的自我描述。它必须基于：

- Git diff；
- 文件哈希；
- 测试结果；
- 评测输出；
- 环境快照；
- Registry 数据。

Reviewer 可以使用同一个 Claude Code 窗口的独立 Skill，但更推荐使用独立、只读的审查模型或进程。

## 20.2 审查阶段

### Pre-run Review

检查是否允许训练。

### Post-run Review

检查结果是否合法、是否可信。

### Promotion Review

检查是否可成为 Best Run、合并主分支或用于论文。

## 20.3 审查清单

- 是否修改冻结模块；
- 是否改变数据划分；
- 是否改变主指标；
- 是否存在数据泄漏；
- 是否改变有效 batch；
- 是否只报告最佳 seed；
- 是否存在未记录后处理；
- 是否缺少 config；
- 是否缺少环境；
- 是否缺少 artifact；
- 是否与实验假设一致；
- 是否重复已有失败实验；
- 是否有合理证据支持结论。

---

# 21. Reproducibility

每个保留实验必须具备：

```text
experiment_id
parent experiment
git commit
patch
config
seed
environment lock
dataset manifest
evaluation manifest
training command
evaluation command
checkpoint hash
metrics
resource usage
logs
report
review result
```

确认实验：

- 对重要结构改动至少运行多个 seed；
- 报告均值和标准差；
- 不能只保留最好一次；
- 若算力不足，必须明确标记单次实验，不得暗示统计稳定性。

---

# 22. Human-in-the-Loop

## 22.1 人工审批点

建议以下操作需要人工审批：

- 首次修改网络主干；
- 修改数据增强语义；
- 修改推理逻辑；
- 超过单轮 GPU 预算；
- 删除注册 artifact；
- 将候选合并主分支；
- 修改 Constitution；
- 生成最终比赛结论；
- 将结果写入论文主表。

## 22.2 人工干预方式

人类可以：

- 暂停；
- 终止；
- 修改目标；
- 调整优先级；
- 批准高风险实验；
- 将某方向加入黑名单；
- 强制确认某实验；
- 标记结果为不可用于比赛。

所有人工操作同样进入审计日志。

---

# 23. AI-ILT Domain Adapter

## 23.1 适配器职责

ILT 特定逻辑必须封装在 `domain_adapters/ai_ilt/`，包括：

- 指标名称；
- 结果解析；
- pattern 分类；
- corner / line-end / dense 区域分析；
- 预测图与 Ground Truth 对齐；
- EPE hotspot 统计；
- PVB 分析；
- 论文常用消融模板。

## 23.2 通用核心不得包含

- ICCAD 专用路径；
- 固定图像尺寸；
- 特定模型名；
- MorphKAN 专用字段；
- 某一数据集的硬编码阈值。

## 23.3 ILT 实验默认指标策略

建议：

```text
Primary: EPE
Secondary: L2, PVB
Constraints: Runtime, GPU Memory
Diagnostics: corner EPE, dense EPE, isolated EPE, worst-case distribution
```

实际指标优先级由项目负责人确认。

---

# 24. 自动消融与论文数据准备

## 24.1 Ablation Planner

当一个结构改动被保留后，系统可生成消融计划：

- Baseline；
- Baseline + A；
- Baseline + B；
- Baseline + A + B；
- 参数敏感性；
- Seed 稳定性；
- 资源对比。

## 24.2 防止组合爆炸

Ablation Planner 应使用：

- 主效应优先；
- 最少必要对照；
- Fractional factorial 或分阶段设计；
- 预算约束；
- 已有证据剪枝。

## 24.3 论文资产

每个重要实验自动生成：

- 表格行；
- Figure 数据；
- 曲线 CSV；
- 样本列表；
- 方法变更摘要；
- 可复现信息；
- 结论可信度；
- 是否可用于主文 / 附录。

Writing Agent 在 v1.0 中只读取这些结构化资产，不直接决定实验结论。

---

# 25. 安全与密钥管理

- API Key 不得写入仓库；
- Claude Code 不得读取未授权凭证目录；
- MCP Server 使用最小权限 token；
- Shell 执行应在容器或受控环境；
- 禁止任意网络上传训练数据；
- 外部检索与本地实验数据隔离；
- 日志中自动脱敏；
- Artifact Store 使用访问控制；
- 比赛私有数据不得进入公共模型上下文。

---

# 26. 可观测性

系统必须提供：

- 当前 Goal；
- 当前实验；
- 当前状态；
- 当前 GPU 使用；
- 本轮耗时；
- 累计预算；
- 当前 Best Run；
- 最近决策；
- 阻塞原因；
- 待审批动作。

建议 Dashboard 页面：

```text
Research Goal
Best Metric
Current Experiment
Loop Progress
GPU Budget
Recent Experiments
Policy Violations
Pending Approvals
```

---

# 27. API 与结构化输出建议

## 27.1 Planner 输出

```json
{
  "goal_id": "GOAL-ILT-001",
  "selected_parent": "EXP-0038",
  "hypothesis": "...",
  "experiment_type": "LOSS_CHANGE",
  "risk_level": "L2",
  "estimated_gpu_hours": 6,
  "approval_required": false
}
```

## 27.2 Decision 输出

```json
{
  "experiment_id": "EXP-0042",
  "decision": "RUN_CONFIRMATION",
  "reason": "EPE improved significantly but only one seed is available",
  "evidence": ["EPE 5.60 -> 5.26", "PVB regression 0.8%"],
  "next_experiment": {
    "type": "CONFIRMATION_RUN",
    "seeds": [17, 29]
  }
}
```

所有 Agent 输出必须通过 JSON Schema 校验，不允许只输出自然语言后直接执行。

---

# 28. Prompt / Skill 规范

## 28.1 Experiment Skill 必须包含

- 当前角色；
- 必须读取的文件；
- 可调用工具；
- 禁止动作；
- 输出 Schema；
- 决策原则；
- 证据要求；
- 停止条件；
- 上下文压缩规则。

## 28.2 核心约束示例

```text
You are the Experiment role of Loop Engineering.
You are not allowed to modify the evaluation contract.
Before editing, inspect the active policy and immutable manifest.
Every code change must map to one explicit hypothesis.
Do not run training before preflight passes.
Do not claim improvement without evaluator output.
Do not overwrite previous experiment artifacts.
When context is compressed, reload constitution, research_state, active policy, and current experiment plan.
```

## 28.3 防 Prompt 漂移

关键约束应同时存在于：

- Constitution；
- Policy Engine；
- MCP 权限；
- Reviewer；
- 自动测试。

Prompt 只是提醒层，不是唯一防线。

---

# 29. Demo 设计

## 29.1 推荐 Demo 目标

输入：

> 在固定 Benchmark、评测指标和资源预算下，自动优化现有 AI-ILT Baseline 的 EPE，并保留完整实验记录。

## 29.2 Demo 流程

1. 展示 Research Goal；
2. 展示不可变模块；
3. 展示当前 Baseline；
4. Agent 分析误差；
5. 生成实验假设；
6. 创建 workspace；
7. 修改代码；
8. Reviewer 检查 diff；
9. 运行训练；
10. 实时显示日志和资源；
11. 自动评测；
12. 生成诊断；
13. 决定保留或回滚；
14. 自动开始下一轮；
15. 展示 Best Run 演化；
16. 输出实验报告和知识记忆。

## 29.3 对照展示

比赛中建议展示：

| 人工流程 | Loop Engineering |
|---|---|
| 人工读取日志 | 自动结构化监控 |
| 人工复制结果 | 自动 Registry |
| 凭经验调参 | 假设与证据驱动 |
| 容易忘记约束 | Constitution + Policy |
| 失败难复盘 | 完整情景记忆 |
| 结果难复现 | Commit + Config + Hash |
| 多轮对话漂移 | 外部状态机 |

---

# 30. 开发路线图

## Phase 0：规范与最小骨架

- Constitution；
- Policy Schema；
- Experiment Schema；
- State Machine；
- Registry；
- Git Worktree；
- 基础 MCP。

## Phase 1：单轮 Experiment Agent

- 自动生成计划；
- 修改代码；
- Preflight；
- 训练；
- 评测；
- 报告；
- 人工决定是否继续。

## Phase 2：自动多轮 Loop

- Diagnosis；
- Decision；
- 自动继续；
- Budget；
- 失败恢复；
- Context Compression。

## Phase 3：科研记忆

- 实验检索；
- 相似失败检测；
- 经验摘要；
- Best Run lineage；
- Knowledge Graph 可选。

## Phase 4：消融与写作接口

- Ablation Planner；
- Table / Figure 数据；
- Writing Agent 接口；
- Reproducibility Report。

## Phase 5：跨领域适配

- ONN；
- Computational Lithography；
- Materials；
- Biology；
- 其他 AI for Research 场景。

---

# 31. v1.0 建议技术栈

- Agent 执行：Claude Code；
- 工具协议：MCP；
- 编排：Python 状态机，后续可评估 LangGraph；
- 数据验证：Pydantic / JSON Schema；
- Registry：SQLite 起步；
- 版本控制：Git + worktree；
- 训练：PyTorch；
- 配置：YAML；
- 实验追踪：自建 Registry，可选接入 MLflow/W&B；
- Artifact：本地对象目录或 MinIO；
- 队列：单机可用 Python worker，后续接入 Redis/Celery；
- 容器：Docker；
- Dashboard：FastAPI + 简单前端；
- 日志：JSON Lines；
- 测试：pytest；
- 静态检查：ruff / mypy；
- 安全：受控 MCP Server + 路径白名单。

---

# 32. 最小可行版本（MVP）

MVP 不应一次实现所有 Agent。建议范围：

1. 单一 AI-ILT 项目；
2. 一个固定 Baseline；
3. 可修改 config、loss 和 model；
4. 固定 evaluation；
5. 支持 3 类实验：超参、Loss、网络模块；
6. 自动完成 5 轮；
7. 支持 OOM 和训练失败恢复；
8. 使用 SQLite Registry；
9. 生成 Markdown 实验报告；
10. 展示 Constitution 阻止违规修改。

MVP 的核心演示价值不是达到最优指标，而是证明：

> 系统能在长期迭代中自主执行、保持约束、积累证据并可复现地改善模型。

---

# 33. 验收测试

## 33.1 权限测试

- Agent 尝试修改 evaluation/core_metrics.py，应被拒绝；
- Agent 尝试通过新文件绕过官方指标，应被 Reviewer 识别；
- Agent 修改允许目录，应通过。

## 33.2 恢复测试

- 训练中强制终止进程；
- 系统重启；
- 能识别 interrupted run；
- 能恢复或生成子实验。

## 33.3 上下文遗忘测试

- 完成多轮后清空聊天上下文；
- 重新启动 Claude Code；
- 系统仍能读取：
  - 冻结范围；
  - 当前目标；
  - Best Run；
  - 最近失败；
  - 下一步计划。

## 33.4 可复现测试

- 使用 Registry 中任一保留实验；
- 在新环境恢复；
- 得到容差范围内相同结果。

## 33.5 决策测试

构造：

- 指标改善；
- 指标退化；
- 次指标严重退化；
- 单 seed 偶然改善；
- OOM；
- 数据集 hash 改变。

系统必须给出符合 Policy 的决策。

---

# 34. 开放问题

v1.0 团队评审时仍需确定：

1. AI-ILT 主指标最终优先级；
2. 哪些模型文件属于 L2 或 L3 风险；
3. 是否允许 Agent 修改数据增强；
4. 何种实验必须人工审批；
5. 单轮和总 GPU 预算；
6. 是否使用独立 Reviewer 模型；
7. 是否接入 MLflow/W&B；
8. 比赛 Demo 使用真实长训练还是缩短版数据；
9. Claude Code 通过何种方式加载 Skills；
10. MCP Server 在本地、容器还是远程运行；
11. Artifact 的存储位置；
12. 开源时哪些数据和配置可以公开。

---

# 35. 最终设计结论

Loop Engineering v1.0 的核心不是创建大量彼此独立的 Agent，而是构建一个可靠的长期科研执行系统：

```text
一个 Claude Code 执行窗口
+ 多角色 Skill
+ Research Constitution
+ Policy Engine
+ MCP 工具层
+ 外部状态机
+ Workspace / Git 隔离
+ 自动 Reviewer
+ 分层科研记忆
+ 可复现的实验 Registry
```

在该架构下，Claude Code 可以拥有较强的代码修改能力，但它不能拥有无限制的项目控制权。真正的控制权由 Constitution、Policy Engine、MCP 权限、Reviewer 和 Git 生命周期共同提供。

Experiment Agent 是 v1.0 的首要实现对象。它应被视为一个“受约束的自主科研工程师”，而不是训练脚本封装或普通超参数搜索器。

AI-ILT 是第一个验证场景。系统的长期目标是形成可迁移到不同 AI for Research 领域的通用 Loop Engineering Framework。

---

## Appendix A：单轮实验标准流程

```text
1. Load Constitution
2. Load Research State
3. Retrieve relevant memory
4. Select parent run
5. Observe evidence
6. Form diagnosis
7. Write falsifiable hypothesis
8. Generate experiment plan
9. Evaluate risk
10. Create branch and worktree
11. Apply minimal code change
12. Run immutable checks
13. Run unit and smoke tests
14. Start training
15. Monitor training and resources
16. Save checkpoints and logs
17. Run protected evaluation
18. Analyze global and subset metrics
19. Review validity
20. Decide keep/reject/confirm/continue
21. Store artifacts
22. Write experiment summary
23. Update Registry and state
24. Compress context
25. Start next iteration or stop
```

## Appendix B：实验报告模板

```markdown
# Experiment EXP-XXXX

## Goal
## Parent Run
## Observation
## Diagnosis
## Hypothesis
## Code Changes
## Configuration
## Constitution Manifest
## Training Summary
## Evaluation Results
## Comparison
## Error Analysis
## Resource Usage
## Reviewer Result
## Decision
## Lessons Learned
## Next Action
## Reproduction Command
## Artifacts
```

## Appendix C：团队分工建议

- 架构负责人：Constitution、Policy、State Machine；
- Agent 工程：Claude Code Skills、Context Builder；
- 平台工程：MCP、Workspace、Registry、Artifact；
- 算法工程：AI-ILT Adapter、训练与评测；
- 审查与测试：Reviewer、Reproducibility、CI；
- Demo 与文档：Dashboard、报告、比赛展示。
