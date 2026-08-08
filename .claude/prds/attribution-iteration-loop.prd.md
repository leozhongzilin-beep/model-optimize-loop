# 归因闭环迭代 (Attribution-Driven Iteration Loop)

> 通过 `/to-prd` 从 `grill-me` 设计访谈产出。决策日志 Q1–Q22 见文末附录（设计权威来源）。
> 状态：**ready-for-agent** — 设计已全部定案，可直接进入分阶段实现计划。

## Problem Statement

当前 loop 调优偏向"遍历试参、做对比实验"：参数效果不佳就直接舍弃该方向。缺少**对效果较差结果的归因分析**，以及**基于问题迭代优化的过程**。

典型失败模式（用户观察）：循环调优时尝试增加 epoch 数量，实验结果反而变差，便直接判定原有 epoch 为最优选择；**并未深究效果下滑的内在原因**（例如大概率是过拟合导致），也没有基于该问题进一步设计对应的改进方案（如增设正则、调整网络结构、增加网络层数等）再次验证迭代。

**整体缺少「问题归因 → 针对性优化」的完整闭环。** 后果：

- 无效方向被过早舍弃，其背后可修复的根因（过拟合 / LR 不当 / 数据模式）未被识别；
- 同一根因在不同方向上反复出现，`learn` 经验文件无法沉淀"该根因的处置对策"；
- 无法区分"方向本身无效"与"方向正确但执行参数不当"，调优决策质量受限。

## Solution

在现有 model-optimize-loop 框架中引入**混合·确定性门控的归因闭环**：

1. **证据采集**：进入 loop 的每个训练方法强制满足 diagnosability 契约（每 epoch 评估 + best checkpoint），训练结束后自动组装**证据信封**（per-testcase 全量 + train-loss 完整曲线 + seed + finetuned/initialized 差值）。
2. **确定性归因**：主指标退化不再直接舍弃，先由纯函数 `diagnosis_engine` 基于信封分类失败模式（过拟合 / 模式退化 / 种子噪声 / 证据不足 / 未知）。
3. **针对性对策迭代**：分类命中的过拟合/模式退化 → 在归因预算（≤3 轮）内生成 REVISION_PACKAGE（方向级对策实验），验证对策效果；种子噪声 → 追加确认实验；证据不足 → 按根因分流处置；预算耗尽才自动舍弃方向。
4. **知识沉淀**：每轮归因的 failure_mode / root_direction / 对策效果写进 `learn` 经验文件，`match_experience` 升级为按 failure_mode 主键结构化检索，使后续归因能检索到"该根因过去的最优对策"。
5. **可追溯呈现**：归因结果回填 `CHANGE_REPORT`，高风险结论（方向耗尽 / 证据不足）经报告通道送达。

核心语义转变：**`final > best` 不再是"方向无效"的宣判，而是"进入归因"的门槛**。

## User Stories

1. 作为操作者，我希望主指标退化时 loop 先自动归因（过拟合 / LR / 噪声 / 证据不足），以便知道方向失败的真实原因，而不是被直接舍弃。
2. 作为操作者，我希望过拟合判定综合四证据（最终权重劣于最优 checkpoint + 训练仍在学 + 训练未回升 + best 前有实质学习），以便区分过拟合与 LR 过大回弹、收敛平台期噪声。
3. 作为操作者，我希望 LR 过大导致的 EPE 回弹不被误判为过拟合，以便针对 LR/优化器设计对策而非错误地加正则。
4. 作为操作者，我希望证据不足的实验不被自动舍弃，以便区分"方法没输出证据"与"方向确实无效"。
5. 作为操作者，我希望采集层失败（parser 没解析到 / 日志截断）自动补跑一次，以便不因工具故障冤枉方向、不消耗归因预算。
6. 作为操作者，我希望方法层缺契约（无每 epoch 打印 / 无 best checkpoint）转人工并标记为 preflight 漏检，以便暴露契约检查漏洞。
7. 作为操作者，我希望 loop 能基于归因结果生成针对性对策实验（REVISION_PACKAGE），以便形成"问题归因 → 对策 → 验证"的迭代闭环。
8. 作为操作者，我希望 REVISION_PACKAGE 是方向级多变量包（is_revision + exploratory），以便一个对策（如"加正则 + 降 LR"）作为因果整体被验证。
9. 作为操作者，我希望对策实验聚焦单一主假设，以便每轮归因 → 对策保持单一可证伪链路。
10. 作为操作者，我希望 REVISION_PACKAGE 在"主指标未恶化（噪声带内）+ 任一副指标改善"时可晋级 Best，以便对策实验的有效结果不被特殊降级。
11. 作为操作者，我希望归因预算 ≤3 轮且按方向独立，以便每个方向都有有限的深入迭代机会，又不至于无限烧预算。
12. 作为操作者，我希望预算耗尽时自动舍弃方向并写入负面经验，以便耗尽后的方向不被反复重试。
13. 作为操作者，我希望 `match_experience` 升级为按 failure_mode 主键检索，以便新失败能快速找到"该根因过去的最优对策"。
14. 作为操作者，我希望归因结果（failure_mode / root_direction / 证据）回填 CHANGE_REPORT，以便完整追溯每轮方向的生命周期。
15. 作为操作者，我希望高风险归因结论（方向耗尽 / 证据不足）经报告通道送达，以便在无会话时也能知道需要介入的点。
16. 作为操作者，我希望诊断引擎的每条 Finding 带证据（信号命中/未命中）与置信度，以便归因结论可审计。
17. 作为操作者，我希望归因引擎是纯函数（给定信封 → 确定性分类），以便与 decision_engine 同等对待、可完整 TDD。
18. 作为操作者，我希望每 epoch 只打印聚合评估行、per-testcase 全量只在最终 epoch 打印，以便保住完整曲线又不让 stdout 体积失控。
19. 作为操作者，我希望证据信封存独立 JSON 文件并在 registry 登记，以便曲线（几百点）不塞进标量表、缺字段成为信号。
20. 作为操作者，我希望进入 loop 的每个方法都满足 diagnosability 契约，以便归因有数据可用，缺契约的方向被拒绝。
21. 作为操作者，我希望 AST 静态注入自动实现每 epoch 评估接入，以便无需模型作者手动改训练循环。
22. 作为操作者，我希望无法自动注入/调整的脚本被严格拒绝（REJECT_INSTRUMENTATION），以便不静默放过无归因数据的方法。
23. 作为操作者，我希望所有自动调整改动走审计日志 + CHANGE_REPORT(INSTRUMENTATION)，以便插桩改动本身可追溯。

## Implementation Decisions

> 决策权威来源为文末附录 Q1–Q22。此处为落地模块清单与接口契约。接口签名、判定表等决策性内容按 `/to-prd` 规则内联（来自设计访谈原型，非实现快照）。

### 模块清单

| 模块 | 新建/修改 | 职责 | 类型 |
|---|---|---|---|
| `orchestration/diagnosis_engine.py` | **新建** | 4 类失败模式确定性分类（纯函数） | **deep module** |
| `orchestration/evidence.py` | **新建** | 证据信封组装 + 落盘 + registry 登记 | **deep module** |
| `orchestration/instrumenter.py` | **新建** | AST 静态注入每 epoch 评估 + 语义等价自动调整 | **deep module** |
| `domain_adapters/ai_ilt/metric_parser.py` | 修改 | 解析每 epoch 聚合行 + train-loss 曲线（从二选一改为同时捕获） | 浅 |
| `orchestration/decision_engine.py` | 修改 | 归因介入分支 + REVISION_PACKAGE 晋级规则 | 纯函数（保持无副作用） |
| `orchestration/state_manager.py` | 修改 | ResearchState 加归因预算字段；apply_decision 递增/归零 | 浅 |
| `orchestration/schema.py` | 修改 | 激活 Diagnosis/Finding + 新字段 + REVISION_PACKAGE 类型 | 底座 |
| `orchestration/learn.py` | 修改 | failure_mode/root_direction/pattern 字段 + 负面经验带对策 + 结构化检索 | 中 |
| `orchestration/change_report.py` | 修改 | backfill_result 加 diagnosis 回填 | 浅 |
| `orchestration/report_channel.py` | 修改 | risk_level 扩展 REVISION_PACKAGE=low、耗尽/证据不足=high | 浅 |
| `orchestration/preflight.py` | 修改 | diagnosability 契约检查（每 epoch + best checkpoint） | 浅 |
| `orchestration/rollback_dispatcher.py` | 修改 | REVISION_PACKAGE 复用 dispatch_rollback + next_experiment 透传 | 浅 |
| `policies/domain/ai_ilt.yaml` | 修改 | 新增 `diagnosis:` 段（阈值参数） | 配置 |
| `tests/`（多文件） | 新建/修改 | 六层测试 + fake 训练脚本集成测试 | 测试 |

### 关键接口契约

**1. 证据信封**（`evidence.py` 组装，缺字段=信号）：

```python
envelope = {
  "experiment_id": str, "seed": int, "epochs": int,
  "train_loss_curve": [float, ...],          # 全部；>500 点降采样
  "eval_metric_curve": [{"epoch":int,"L2":f,"PVB":f,"EPE":f}, ...],  # 每 epoch 一行
  "final": {"L2": f, "PVB": f, "EPE": f},    # 最终权重指标
  "best": {"L2": f, "PVB": f, "EPE": f},     # best checkpoint 指标（Q18 门槛）
  "per_testcase": [{"idx":int,"L2":f,"PVB":f,"EPE":f}, ...],  # 仅最终 epoch
  "finetuned_vs_initialized": {"L2_delta": f, "EPE_delta": f},
}
```

**2. 归因引擎**（`diagnosis_engine.py`，纯函数）：

```python
def diagnose(*, envelope, baseline, best_metrics, params: DiagnosisParams) -> Diagnosis
# → schema.Diagnosis；failure_mode ∈ {OVERFITTING, PATTERN_REGRESSION, SEED_NOISE,
#   INSUFFICIENT_EVIDENCE, UNKNOWN}；每条 Finding 带 evidence（信号命中/未命中）+ confidence
# 信封缺字段不抛异常 → 返回 INSUFFICIENT_EVIDENCE
# 判定规则：Q18 判定表（见附录），单标签 dominant
```

**3. 决策引擎介入**（`decision_engine.py`，纯函数不变式保持）：

```python
def evaluate(*, result, baseline, goal, experiment_id, best=None, ...,
             diagnosis=None, attribution_rounds=0, is_revision=False) -> Decision
# 仅在"主指标退化 → primary_regressed_rollback"分支介入归因：
#   OVERFITTING/PATTERN_REGRESSION 且 预算未满 → ROLLBACK + next_experiment=REVISION_PACKAGE
#   SEED_NOISE → RUN_CONFIRMATION（补 seed）
#   INSUFFICIENT_EVIDENCE → REQUEST_HUMAN_REVIEW（方法层）/ 采集层自动补跑（引擎外处理）
#   预算耗尽 → REJECT + 方向舍弃（O1）
# REJECT（持平/微动）不触发归因、不生成 revision
# REVISION_PACKAGE 晋级（Q20）：
#   is_revision 且 prim_chg > -seed_noise_band 且 任一副指标改善 → KEEP_AS_BEST
```

**4. REVISION_PACKAGE 生命周期**（`rollback_dispatcher.py` 复用）：

```
decision_engine 返回 ROLLBACK + next_experiment{type: REVISION_PACKAGE, is_revision, ...}
→ dispatch_rollback（既有：撤销 + 记账 + 状态机收尾 + teardown）
→ next_experiment 透传进 active_run.json
→ 下一轮 FORM_HYPOTHESIS 读取，作为方向级多变量包（exploratory=true）
risk_level = L2（自动放行，不停 loop）；消耗 attribution_rounds
预算耗尽 → O1 自动舍弃 + 负面经验（附"对策+效果"）
```

**5. diagnosability 契约**（`preflight.py`）：

- 每 epoch 评估（聚合行）+ best checkpoint 保存 = 硬性准入
- kickoff 一次性校验；每轮 preflight 阻断检查（缺失 → REJECT_INSTRUMENTATION）
- 契约检查失败 / 自动调整失败 → 严格拒绝，不静默放过

**6. AST 静态注入**（`instrumenter.py`，P1）：

- 训练前自动注入每 epoch 评估调用到 `for epoch in range(...)` 循环末尾，生成改写副本（不污染原文件）
- 非规范脚本自动语义等价调整（仅评估机制相关；loss/optimizer/scheduler/crop 零改动，留在模型作者训练循环）
- 无法调整 → REJECT_INSTRUMENTATION；所有自动调整走 CHANGE_REPORT(INSTRUMENTATION) + events.jsonl 审计

**7. 配置**（`ai_ilt.yaml` 新增 `diagnosis:` 段）：

```yaml
diagnosis:
  seed_noise_band: 0.02                 # Q18 门槛 & SEED_NOISE 判据
  max_attribution_rounds: 3             # 归因预算（Q10）
  train_decline_threshold: 0.01         # 后1/3 vs 前1/3 仍降
  train_divergence_threshold: 0.03      # train[-1] vs train_min 回升上限
  learned_before_best_threshold: 0.05   # best 前下降量下限
  pattern_top_decile_contribution: 0.60 # PATTERN_REGRESSION 判据
  overfit_eval_worsening_k: 5           # best 后 eval 恶化趋势窗口
```

### 架构决策要点

- 归因引擎为**通用纯函数**（曲线形态判断跨域可复用）；per-testcase 分组统计调用 `error_analyzer.group_metrics`（领域特化），不重复实现。
- `Diagnosis` / `Finding` / `error_analyzer` 三个现有死代码/零调用模块被激活，不留僵尸。
- LLM 层（experiment agent 即 Claude Code）只填 `next_hypotheses` 对策；框架门控路由，不生成对策。
- decision_engine 保持纯函数：归因介入产生**新的 Decision（含 next_experiment）**，副作用（回滚/补跑/审计）全部在判定之外由调度层执行。
- REVISION_PACKAGE **不新增 DECISION_TYPE**，作为 `next_experiment.type` 复用现有 ROLLBACK 决策枚举。

## Testing Decisions

**测试哲学**：只测外部行为（给定信封/指标 → 期望分类/决策），不测实现细节。归因引擎与 decision_engine 扩展均为纯函数，可完整黑盒 TDD。

| 层 | 测试内容 | 关键断言 |
|---|---|---|
| **归因引擎单测** | 构造 4 类输入 → 断言分类正确 | OVERFITTING（train↓ + eval↑ + 四证据 AND）、PATTERN_REGRESSION（top 5% 贡献 ≥60%）、SEED_NOISE（\|Δ\|<band）、INSUFFICIENT_EVIDENCE（缺曲线）；**冲突信号 → 单标签 dominant 裁决**；LR 过大（train 回升）/收敛平台（train 走平）→ 不判过拟合 |
| **decision_engine 扩展单测** | 归因介入分支 | 退化+OVERFITTING+预算未满 → ROLLBACK+revision 包；SEED_NOISE → RUN_CONFIRMATION；INSUFFICIENT → REQUEST_HUMAN_REVIEW；预算耗尽 → REJECT；REJECT（持平）不触发 revision；revision 主指标 >−band + 副指标改善 → KEEP_AS_BEST |
| **evidence 单测** | 信封组装 + 持久化 | per-epoch 聚合行 + 最终 per_testcase 全量 + train-loss 曲线同时解析（不再二选一）；降采样；缺字段=信号；registry artifacts 登记 |
| **instrumenter 单测** | AST 注入 + 自动调整 | 规范脚本注入成功；非规范脚本自动调整后注入；无法调整 → REJECT_INSTRUMENTATION；语义等价（loss/优化器零改动） |
| **learn 单测** | 三字段 + 负面经验 | failure_mode/root_direction/pattern 落库；耗尽方向写"对策+效果"；match_experience 按 failure_mode 主键检索 |
| **state_manager 单测** | 预算计数 | REVISE +1、耗尽归零、按方向独立 |
| **preflight 单测** | diagnosability 契约 | 缺每 epoch 打印 / 缺 best checkpoint → FAIL；契约缺失方向 → REJECT_INSTRUMENTATION |
| **集成测试** | 完整归因闭环 | fake 训练脚本（模拟 train↓ + EPE 退化）→ E1 失败 → 诊断 OVERFITTING → E2 revision 包 → 收敛或 3 轮耗尽自动舍弃 |

**Prior art**：纯函数 TDD 沿用 `tests/test_decision_engine.py` 模式；fake 训练脚本沿用 `tests/loop_harness.py::FAKE_TRAIN_SCRIPT` + `write_fake_train` 先例（真实 subprocess + 打印 LithoBench 标准评测行）；副作用防护沿用 `assert_framework_untouched` fixture（真实框架目录快照逐字节不变）。

**覆盖率要求**：新模块 ≥80%；归因引擎与 decision_engine 扩展为最高优先（最核心判定链，覆盖率目标 ≥90%）。

## Out of Scope

- 移除 approval_gate / watchdog 人工闸门 — **保留**
- 改造 decision_engine 为非纯函数 — 归因副作用全部在判定之外
- 引入 Python 侧推送基建（winotify / webhook）— 沿用"下次会话呈现"兜底
- LLM 自动生成对策（无需框架实现——experiment agent 本就是 LLM，只约定接缝）
- 增加 4 类以外的失败模式分类（LR/欠拟合 → UNKNOWN，v1 不强绑定）
- 修改 agent-driven 框架哲学（执行窗口仍是 Claude Code）
- 离线超参调优 / 贝叶斯优化等自动搜索算法（v2 候选）

## Delivery Milestones

| # | Milestone | Outcome | Status | Plan |
|---|---|---|---|---|
| 1 | **证据信封**：metric_parser 每 epoch 解析 + evidence.py 组装/落盘/登记 + ai_ilt.yaml diagnosis 段 | 每轮训练产出完整信封；缺字段=信号 | done | — |
| 2 | **归因引擎**：diagnosis_engine.py + 四证据判定表 + 激活 schema.Diagnosis | 4 类失败模式确定性分类，TDD 全绿 | done | — |
| 3 | **决策介入**：decision_engine 归因分支 + REVISION_PACKAGE 晋级 + state_manager 预算 | 退化不再直接舍弃，按分类路由 | done | — |
| 4 | **诊断契约**：preflight diagnosability 检查 + instrumenter AST 注入 | 新方法强制满足契约；缺契约拒绝 | done | — |
| 5 | **对策闭环**：rollback_dispatcher 复用 + REVISION_PACKAGE 生命周期 + 预算耗尽舍弃 | E1 失败 → 归因 → E2 对策包 → 收敛/耗尽 | done | — |
| 6 | **知识沉淀**：learn 三字段 + 负面经验带对策 + match_experience 结构化检索 | 新失败可检索过去最优对策 | done | — |
| 7 | **呈现**：CHANGE_REPORT 归因回填 + report_channel 风险分级 | 归因结论可追溯、高风险送达 | done | — |

## Open Questions

（grill-me 已全部定案，无遗留。实现阶段如有冲突以附录决策日志为准。）

## Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| 分类器误判（LR 过大被当过拟合） | 中 | 对策错配浪费预算 | 四证据 AND 双条件 + 显式排除 LR/收敛；UNKNOWN 兜底转 LLM |
| AST 注入破坏训练脚本语义 | 低 | 训练结果失真 | 语义等价改写 + 改写副本不污染原文件 + 注入单测 + REJECT_INSTRUMENTATION |
| 信封过大（MetalSet 1642 testcase） | 高（已接受） | 存储膨胀 | per_testcase 仅最终 epoch；train 曲线 >500 降采样；JSON 文件不入 SQLite |
| 归因预算耗尽后方向被过早舍弃 | 中 | 漏掉可修复方向 | 预算 ≤3 可调；耗尽写负面经验带对策，后续可人工复审 |
| preflight 契约漏检 | 低 | 无证据的方向进入循环 | INSUFFICIENT_EVIDENCE 方法层转人工 + 反哺 preflight 自检 |

---
*Status: ready-for-agent — 设计定案完成（Q1–Q22），等待分阶段实现。*

---

## 附录 A：决策日志 Q1–Q22

> 来源：`/grill-me` 设计访谈（model-optimize-loop 归因闭环优化）。本日志为设计权威来源，正文 Implementation Decisions 为落地映射。

| # | 决策点 | 定案 |
|---|---|---|
| Q1 | 归因架构 | **混合·确定性门控（方案 C）**：确定性引擎提取证据 + 分类失败模式，LLM 在目录内选对策，框架门控路由 |
| Q2 | 证据契约 | 持久化 per-testcase 全量 + 完整 train-loss 曲线 + seed + finetuned/initialized 差值；**缺字段=信号**（证据不足不自动舍弃） |
| Q3 | diagnosability 契约 | 每 epoch 评估 + best checkpoint 为硬性准入；kickoff 一次性校验 + preflight 阻断检查 |
| Q4 | 适用范围 | 仅新方法用模板；旧脚本契约检查 |
| Q5 | 评估接入方式 | **X1**：训练脚本内调用框架评估已有脚本，由 loop 自动注入（非作者手动添加） |
| Q6 | 注入机制 | **P1**：AST 静态注入到 `for epoch in range(...)` 循环末尾，生成改写副本不污染原文件 |
| Q7 | 自动调整 | 语义等价改写（仅评估机制相关；loss/optimizer/scheduler/crop 零改动留在作者训练循环）+ CHANGE_REPORT(INSTRUMENTATION) + events.jsonl 审计；失败→严格 REJECT_INSTRUMENTATION |
| Q8 | REVISE 生命周期 | **R-B 方向级包**（REVISION_PACKAGE：is_revision + exploratory），作为多变量因果包，复用 ROLLBACK 机制带 next_experiment |
| Q9 | 分类器 v1 | 4 类硬判（OVERFITTING / PATTERN_REGRESSION / SEED_NOISE / INSUFFICIENT_EVIDENCE）；LR/UNDERFITTING→UNKNOWN；噪声带进 ai_ilt.yaml diagnosis 段；单标签 dominant |
| Q10 | 归因预算 | ≤3 次；预算耗尽→O1 自动舍弃 + 负面经验；按方向独立 |
| Q11 | 预算载体 | ResearchState 加 root_direction + attribution_rounds；REVISE 消耗 iterations_used |
| Q12 | learn 扩展 | failure_mode/root_direction/pattern 字段 + 负面经验附对策效果 + match_experience 结构化检索（failure_mode 主键） |
| Q13 | 状态机 | 归因挂 ANALYZE_RESULTS；DIAGNOSE_FAILURE 保留给运行失败；decision_engine 接收 diagnosis 入参 |
| Q14 | 决策引擎扩展 | evaluate 加 diagnosis/attribution_rounds 入参；核心判定链不动；仅"主指标退化→ROLLBACK"分支介入归因；REJECT（持平/微动）不触发 revision；REVISION_PACKAGE 作为 next_experiment.type，不新增 DECISION_TYPE |
| Q15 | 呈现 | diagnosis 回填 CHANGE_REPORT.jsonl + 人类可读一行归因摘要；风险分级 REVISION=low，预算耗尽/证据不足=high |
| Q16 | 测试策略 | 六层测试 + fake 训练脚本集成测试（模拟 train↓ + EPE 退化走通 E1→归因→E2→耗尽）；TDD 先行 |
| Q17 | 证据信封 | 每 epoch 1 行聚合评估 + 最终 epoch 全量 per_testcase；train-loss 全曲线（>500 降采样）；存 `memory/evidence/<exp_id>.json` + registry artifacts 登记；缺字段=信号 |
| Q18 | 分类判定 | 过拟合 = `final 劣于 best ∧ train 仍在降 ∧ train 未回升 ∧ best 前有实质学习`（四证据 AND）；LR 过大（train 回升）/收敛平台（train 走平）显式不判过拟合→UNKNOWN；`final>best` 只是归因门槛；量化参数见正文 ai_ilt.yaml diagnosis 段 |
| Q19 | 归因引擎模块 | `orchestration/diagnosis_engine.py` 通用纯函数 `diagnose(envelope, baseline, best, params) -> Diagnosis`；激活 schema.Diagnosis/Finding 死代码；per-testcase 分组复用 error_analyzer；INSUFFICIENT_EVIDENCE 不抛异常；LLM 只填 next_hypotheses |
| Q20 | REVISE 审批 | REVISION_PACKAGE 定 L2 自动放行；主指标 >−seed_noise_band 且任一副指标改善 → KEEP_AS_BEST（仅限 revision）；主指标真退化仍走归因/耗尽舍弃；对策聚焦单主假设 |
| Q21 | 证据不足处置 | INSUFFICIENT_EVIDENCE 按根因分流：采集层失败自动补跑（不耗预算）；方法层缺失转人工 + preflight 漏检信号 |
| Q22 | 产出物 | 决策日志 + 新 PRD 文件（本文）+ 分阶段实现计划 |

### Q18 判定表（内联于决策日志）

```
前置信号（从信封 + baseline + best 计算）：
  learned_before_best     best 前 train loss 相对下降 ≥ learned_before_best_threshold
  train_still_declining   后 1/3 train 均值 < 前 1/3 train 均值 × (1 − train_decline_threshold)
  train_not_diverging     train[-1] ≤ train_min × (1 + train_divergence_threshold)
  final_worse_than_best   final_EPE > best_EPE × (1 + seed_noise_band)
  eval_worsening_trend    best 后最后 K 个 epoch eval 呈恶化趋势（秩相关/斜率）

判定（按序，单标签 dominant）：
  INSUFFICIENT_EVIDENCE   信封缺任一关键字段（优先级最高）
  OVERFITTING             final_worse ∧ train_still_declining ∧ train_not_diverging ∧ learned_before_best
                          （eval_worsening_trend 命中 → confidence↑）
  PATTERN_REGRESSION      无 overfit 信号；per-testcase top 5% 贡献 ≥ 60% 总退化量
  SEED_NOISE              主指标退化 |Δ| < seed_noise_band 且无上述两类信号
  UNKNOWN                 有退化但无以上信号 → 转 LLM 判断
```
