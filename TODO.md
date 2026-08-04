# TODO — model-optimize-loop 整体实现任务清单

> 依据：[PRD.md](PRD.md) §4.3（深模块 M1–M11）与 §9（6 步构建顺序）。
> 勾选状态随实现推进更新。测试优先（TDD）：先写 `tests/` 再实现（PRD §6）。
> 标注 `[并行会话已有]` 的项 = 当前由并行实现会话产出的文件（**未提交 git**，归其所有）。

## Phase 0 — 骨架与确定性守卫

### P0.1 宪法与策略（配置层）
- [x] `constitution/` — [并行会话已有] constitution.md / immutable_paths.yaml / protected_symbols.yaml / evaluation_contract.yaml / reproducibility_rules.yaml
- [x] `policies/` — [并行会话已有] global / experiment / resource / stop / approval / domain/ai_ilt.yaml
- [ ] 校验：immutable_paths 覆盖领域仓库真实冻结路径（`lithobench/`、`config/lithosimple.txt`、`dataset/`、`kernel/`、`benchmark/`）；evaluation_contract 编码 L2/PVB LithoBench 标准（0.5 二值化 ×255 + torch.norm p=2）
- [ ] `schemas/*.schema.json`（JSON Schema，与 orchestration/schema.py 双源一致）

### P0.2 守卫层核心模块（PRD §4.3）
- [x] **M1 schema** — [并行会话已有] `orchestration/schema.py`（ResearchGoal/Candidate+假设块/Decision 等 + 校验规则）+ `tests/test_schema.py`
- [x] **M5 decision_engine** — [并行会话已有] `orchestration/decision_engine.py`（falsification / trade_rules / primary_floor / Best-Pareto）+ `tests/test_decision_engine.py`
- [x] `orchestration/_common.py` — [并行会话已有] 共享工具
- [ ] **M2 policy_engine**：分层 YAML 合并（Constitution>Human>比赛>Global>Domain>Goal>Experiment>Agent）→ PermissionEnvelope 输出
- [ ] **M3 approval_gate**：L0–L5 风险→审批矩阵；L5 硬拒；human_override 输入；审计
- [ ] **M4 preflight**：immutable_paths / protected_symbols（AST/函数哈希）/ config schema / manifest hash / smoke test → 结构化报告
- [ ] **M6 registry**：SQLite 五表（experiments/metrics/artifacts/decisions/resource_usage）+ lineage 查询 + events.jsonl + results.tsv 导出
- [ ] **M7 state_manager**：research_state.json / active_run.json 转换 + 断点恢复
- [ ] **M9 context_builder**：→ `state/context_bundle.md`（宪法摘要+Goal+Best+最近3–5实验+语义检索+代码结构+资源）

### P0.3 测试（PRD §6，测试优先）
- [ ] tests 覆盖：policy_engine（优先级链/合并）、approval_gate（L0–L5）、preflight（路径/符号拒绝）、registry（lineage/恢复/无改善判定）、context_builder（最小字段）
- [ ] `pytest` 全绿；`ruff` 通过

## Phase 1 — 执行层与 Skill

### P1.1 执行后端
- [ ] **M8 runner**：`local` + `ssh` 双后端；超时/日志重定向/资源采样/退出码分类（crash/timeout/OOM/NaN/invalid）；scp 结果回传；审计日志
- [ ] runner 测试：fake 命令（正常/非零退出/超时/缺指标）+ 命令构造正确性

### P1.2 领域适配
- [ ] **M10 domain_adapters/ai_ilt/**：adapter.py（入口/命令构造）、metric_parser.py（基于 `lithobench/model.py::ModelILT.evaluate()` 实际输出）、error_analyzer.py（corner/dense/isolated）、policy.yaml
- [ ] 实读确认：`codes/lithobench-main/lithobench/model.py` evaluate 返回结构；`train.py`/`test.py` 入口参数（PRD §8 开放项 1）
- [ ] metric_parser 测试：构造评测输出→正确 EPE/L2/PVB/runtime/peak_memory

### P1.3 Skills（角色包装层）
- [ ] **kickoff**（交互式 intake，PRD §4.10 十三项提问 + schema 校验 → research_goal.json）
- [ ] **experiment**（单轮协议：读 context_bundle → 读 envelope → 假设 → 改代码 → preflight → 跑 → 诊断 → 决策 → 摘要）
- [ ] **reviewer**（日常复核 + 晋级/高风险派发独立只读子代理）
- [ ] **memory**（写语义/情景记忆 200–500 字摘要）
- [ ] **reporting**（Markdown 实验报告）

## Phase 1 收尾 — 真实闭环

- [ ] 本地（RTX 4070）跑通一次缩短版 smoke 实验全流程（不启真训练）
- [ ] `/loop-start` 验证 kickoff intake → research_goal.json → 启动包
- [ ] 真实 5 轮闭环：改配置→训练→评测→记账→诊断→决策→摘要→下一轮
- [ ] Spec §33 验收：权限测试（改 evaluation 被拒）、恢复测试（中断恢复）、上下文遗忘测试（清上下文仍读冻结范围/Goal/Best）、决策测试（构造指标场景验证 Decision）
- [ ] 产出第一份 `reports/EXP-XXXX.md` 与完整 `state/research_goal.json`

## 已提交 git 基线

| 仓库 | commit | 内容 |
|---|---|---|
| codes/lithobench-main | `e08f016` | 456 文件源码+配置（数据/checkpoint/experiment 输出已忽略） |
| model-optimize-loop | `0e28498` `fc292fa` | PRD.md + .gitignore；CLAUDE.md + README.md + pyproject.toml + 骨架 |

> ⚠️ 并行实现的代码文件（constitution/、policies/、orchestration/*.py、tests/*.py）当前**未提交**——由并行会话负责，完成后自行 commit。此处勾选状态与文件存在性为准，git 状态随时可能变化。
