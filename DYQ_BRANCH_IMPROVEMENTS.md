# dyq 分支改进说明（相对 main）

> 本文档逐项说明 `dyq` 分支在 `main` 分支基础上所做的每一处改动。
> 生成日期：2026-08-13。分支净差异（`git diff main..dyq`）：
> 清理前 **85 个文件，+20,627 / −134 行**；清理僵尸代码后 **73 个文件，+7,553 / −140 行**（见 §8）。

---

## 0. 分支关系

```
                    b3f137f  dyq_0810_loop优化（合并基点）
                        │
        ┌───────────────┴────────────────┐
        │ main                            │ dyq
  9697563 Revert b3f137f                 e049bdd  dyq_0812_loop优化
  209d52f Revert e64b010                 ac7adc6  dyq_0812_loop优化
  1a1963e Revert 5b40f80                 （+ 清理提交 eccf6f3）
  5744a5b Revert e51ad6a
        │
    5744a5b main（HEAD）
```

- **main** 把 dyq 的 0809/0810 四个提交全部 revert 掉了（另有 `revert-dyq-commits` 分支保存同一状态）。
- **dyq** 保留了 0809/0810 的工作，并在此基础上追加 0812 的两个提交。
- 因此 `git diff main..dyq` 的净差异 = **0809/0810 全部内容 + 0812 新增内容**。

| dyq 侧提交 | 内容 | main 侧对应操作 |
|---|---|---|
| `e51ad6a`（0809 记忆和经验） | SL_ILT 宪法/策略切换 + 经验库 + 远程工具链 | 被 `5744a5b` revert |
| `5b40f80`（0810） | 多种子确认 + 负面经验记录 + 决策/学习增强 | 被 `1a1963e` revert |
| `e64b010`（0810） | Phase System（phase_manager/search_table/hpo_adapter） | 被 `209d52f` revert |
| `b3f137f`（0810） | CLAUDE.md 阶段系统文档 | 被 `9697563` revert |
| `e049bdd`（0812） | M7 机制诊断接入决策/学习/上下文/Skill | main 无 |
| `ac7adc6`（0812） | M7 六个诊断模块 + 诊断手册 + 评测/启动脚本 + 测试 | main 无 |

---

## 1. SL_ILT 领域切换：宪法三层保护整体改写（e51ad6a）

main 的宪法针对原 `codes/lithobench-main` 布局；dyq 将其整体改写为 **SL_ILT 部署形态**
（`repo_root: ".."`，即 NH_ILT-2.0.1 领域仓）。

### 1.1 `constitution/evaluation_contract.yaml`（+63/−0）

| 改动点 | main | dyq |
|---|---|---|
| 评测流水线 | 泛化描述 | 锁定 `lithobench/evaluate.py::evalRaw` → `pyilt.evaluation.Basic/EPEChecker`，API 与数值与官方 LithoBench 实现兼容 |
| 基准范围 | 无限制 | **MetalSet ONLY**（10 个官方 ICCAD-2013 M1 tile）；ViaSet/StdMetal/StdContact 被 CLI 拒绝 |
| 掩膜/成像 | 未声明 | 最近邻上采样 2048×2048、0.5 二值化 |
| L2/PVB 公式 | ×255 + torch.norm(p=2) | sum-of-squares 计数形式（与 ×255 norm 单调等价、排名一致），与 `pyilt.evaluation.Basic.run` 一致，并由 `tests/test_evaluation.py` 钉死（M1_test1：L2=116184, PVB=45874, EPE=86） |
| 冻结光刻参数 | 7 项 | 保持 7 项，补充 PrintThresh=0.5 / PrintSteepness=50.0 / DoseNom=1.00 数值 |
| contract_files | 4 项 | 扩展到 9 项：增加 `lithobench/test.py`、`ilt/evaluation.py`、`ilt/litho.py`、`ilt/holography.py` |
| 数据集清单来源 | `benchmark/ICCAD2013/M1_test*.glp` | 改为 `third_party/lithobench/...` 下的 glp/内核/尺度文件 |

### 1.2 `constitution/immutable_paths.yaml`（+58/−50）

- 新增冻结：**SL_ILT 光刻物理**（`**/ilt/litho.py`、`ilt/holography.py`、`ilt/evaluation.py`、`ilt/glp.py`）
- 新增冻结：`**/pyilt/**`、`**/config/lithosimple.txt`、`**/tests/test_litho.py`、`**/tests/test_evaluation.py`（钉死数值的测试套件）
- 新增冻结：`**/outputs/**`；扩展 `**/*.pt` / `**/*.pth` / `**/*.glp` 全量模式
- 白名单新增：`**/ilt/models.py`、`**/ilt/synthetic.py`
- 注释全部英文化（部署时由 `deploy/setup_optimizer.py` 安装）

### 1.3 `constitution/protected_symbols.yaml`（+35/−5）

新增 SL_ILT 物理与评测符号保护（源码 hash 不得变化）：

- `ilt/litho.py`：`blockmul` / `aerial_image` / `coherent_fields` / `coherent_point_field` /
  `_AerialFn.forward` / `_AerialFn.backward` / `LithoSim.forward` / `LithoSim.aerial3`
- `ilt/evaluation.py`：`official_metrics` / `epecheck_split` / `boundaries` / `_check`
- `ilt/holography.py`：`HolographicSynthesis.field_to_gray`
- 并精简 `lithobench/evaluate.py`（`evalRaw`/`shots`/`evaluate_and_report`）、
  `model.py`（+`ModelILT.mask_for`）、`dataset.py`（+`getTargets`）、`train.py`（+`build_config`）

### 1.4 领域策略双份同步改写（+77/+57）

`policies/domain/ai_ilt.yaml` 与 `domain_adapters/ai_ilt/policy.yaml`（权威来源）同步改写：

| 改动点 | main | dyq |
|---|---|---|
| repo_root | `../codes/lithobench-main` | `..` |
| 模型变体 | 13 个 KAUNetILT/KAN 系列 | `dev/SLILTBaseline.py`、`dev/SLILTWide.py` |
| 基准 | 无限制 | `allowed_benchmarks: ["MetalSet"]` |
| 默认训练 | batch=4, epochs=2 | batch=8, epochs=4 |
| 可调参数白名单 | 基础 5 项 | 新增 11 个 SL_ILT 专属旋钮：`model_base`(8–96) / `model_depth`(2–6) / `w_l2` / `w_pvb` / `w_bin` / `w_field` / `w_edge` / `beta_start` / `beta_end` / `holo_eps_rel` / `holo_support_rel` |

### 1.5 宪法基线随动更新

- `state/protected_symbol_baseline.json`：符号 hash 基线按新保护清单重录
- `state/constitution_manifest.json`：immutable/evaluation/dataset 三个聚合 hash 随新契约重算

---

## 2. 远程训练/评测工具链 `scripts/`（e51ad6a + ac7adc6，保留 28 个）

0812 会话以远程 GPU 服务器（`172.50.248.41`）为主要算力，dyq 沉淀了一整套工具链：

**远程执行与部署（e51ad6a）**
- `remote_exec.py`（276 行）— SSH 远程执行助手（paramiko，读 `state/.server_config.json`，上传时自动跳过凭据文件）
- `upload_tar.py` — 打包上传项目到服务器；`deploy_and_launch.py` — 一键上传+启动
- `server_setup_step1.py` / `server_check.sh` / `server_install_deps.sh` / `server_setup_check.sh` — 服务器环境搭建与检查
- `gpu_monitor_local.py` / `monitor_gpu.sh` — 本地/远程 GPU 状态监控

**训练启动（e51ad6a）**
- `run_baseline.sh` — SLILTBaseline 基线训练；`run_experiment.sh` — 通用变体训练入口
- `run_finetune.sh` — Stage3-only 微调；`run_seed42.sh` — 多种子复验

**评测与修补（ac7adc6）**
- `gpu_eval_patched.sh`（133 行）— 修复设备放置的 GPU 评测；`patch_eval.py` — 修补 `pyilt/evaluation.py` 的 GPU 设备放置
- `eval_via_test.sh` / `eval_all.sh` / `eval_attn2.sh` — 走官方 `lithobench/test.py` 的批量评测
- `run_eval_batch.py` / `run_gpu_eval.py` — 远程批量评测

**P1/P3 实验编排（ac7adc6）**
- `launch_p1_mhsa.sh` / `launch_p1_se.sh` / `run_mhsa.sh` / `run_se.sh` / `launch_se.py` — MHSA/SE 架构实验
- `launch_p3_all.sh` — 4 个 P3 Loss 实验分 GPU 并行
- `run_ep10_s42.sh` / `run_ep12.sh` — 长训练（10/12 epochs）

> ⚠️ `state/.server_config.json`（含服务器凭据）已**停止 git 跟踪**并加入 `.gitignore`，
> 本机文件保留，脚本照常读取。

---

## 3. 经验沉淀：`memory/*.md` + 索引（e51ad6a）

新增 7 个经验文件（评审驱动的方法论沉淀）+ 根目录 `MEMORY.md` 索引：

| 文件 | 内容 |
|---|---|
| `memory/optimization-priority-order.md` | 用户规则：严格分层优化（架构→训练→调参），每层穷尽 |
| `memory/root-cause-analysis.md` | 用户规则：根因分析而非盲调参数 |
| `memory/monitoring-frequency.md` | 用户规则：每 2 分钟检查 GPU 和训练状态 |
| `memory/seed-overfitting.md` | 项目规则：固定 seed 做 adaptive search 的统计陷阱 |
| `memory/llm-vs-hpo.md` | 项目规则：LLM 决定搜什么，数值优化器决定搜多少 |
| `memory/negative-observations.md` | 项目规则：REJECT 实验 = negative evidence |
| `memory/paired-seed-comparison.md` | 项目规则：per-seed 差值而非独立均值 |
| `MEMORY.md` | 全部经验的索引（会话加载入口） |

---

## 4. Phase System：两级状态机（e64b010 + b3f137f）

### 4.1 `orchestration/phase_manager.py`（新，503 行）

Global Research Phase 状态机，确定性执行：

- `load_plan` / `save_plan` — 读写 `state/research_plan.yaml`
- `check_experiment(type)` — 阶段权限矩阵：当前阶段不允许的实验类型直接拦截（返回拒绝原因）
- `check_supporting_calibration(type, changes)` — P1 的 Supporting Calibration（仅 `stage3.lr` ∈ {1e-4, 2e-4, 3e-4}，最多 6 次）
- `check_transition(target)` / `advance_phase(reason)` — 阶段切换前置校验与推进
- `request_reopen(target, reason, evidence)` — 有证据的 Phase Reopen（禁止无证据跳阶段）
- `evaluate_exit_gate(...)` / `exit_gate_status()` — Exit Gate 评估（required_experiments / required_confirmations / require_multi_seed / unresolved_hypotheses_max）
- `phase_context()` — 供 context_builder 注入的阶段上下文
- `rebase_to_earliest_unmet(...)` — 多阶段 Gate 评估后回退到最早未满足阶段

### 4.2 `orchestration/search_table.py`（新，121 行）

结构化实验特征表：`build_feature_table` / `filter_by_phase` / `to_dataframe` / `feature_matrix`
——把实验历史组织成按阶段过滤的特征矩阵，供阶段决策与 HPO 使用。

### 4.3 `orchestration/hpo_adapter.py`（新，121 行）

可插拔 HPO backend：`HPOSearchSpace`（含 `from_tunable_params` 从 policy 白名单自动构造搜索空间）、
`RandomSearch`、`HPOAdapter`（`suggest()` 采样 + `update()` 回传指标）。

### 4.4 `state/research_plan.yaml`（新，212 行）

六阶段研究计划（当前 P0）：

| 阶段 | 名称 | 允许类型（示例） | Exit Gate |
|---|---|---|---|
| P0 | Diagnosis & Baseline | BASELINE_REPRODUCTION / ABLATION / BUG_FIX | 3 实验 + 1 确认 + multi-seed + 报告 |
| P1 | Architecture Optimization | ARCHITECTURE_CHANGE / CONFIRMATION_RUN / ABLATION | 5 实验 + 2 确认 + Supporting Calibration(≤6) |
| P2 | Training Strategy | CONFIRMATION_RUN / TRAINING_STRATEGY_CHANGE / ABLATION | 4 实验 + 2 确认 + multi-seed |
| P3 | Loss Design | LOSS_CHANGE / ABLATION / CONFIRMATION_RUN | 3 实验 + 1 确认 + multi-seed |
| P4 | Hyperparameter Optimization | HYPERPARAMETER_SEARCH（机制闸门豁免） | 5 实验 + 3 确认 |
| P5 | Robustness & Final Verification | 多种子验证类 | 3 实验 + 3 确认 |

冻结成果：`r2_6seed_mean=4.13±0.39`、`r2_best_EPE=3.7`、`r2_tc2_bottleneck=70% of EPE from TC2`、`r3_P1_target=3.33`。

### 4.5 `state/migration_report.md`（新）

24 个历史实验按六阶段迁移归档（P0:3 / P1:7 / P2:5 / P3:5 / P4:4）；
Best 标注 single_observation（EXP-034-S3LR2E4, EPE=4.9）与 confirmed（S3 LR=3e-4 多种子 5.60）区分。

### 4.6 `CLAUDE.md`（b3f137f）

新增 "Phase System（M4 — 两级状态机）" 章节：P0–P5 阶段链、19 步局部实验环、
Phase 权限示例、新增模块索引、Context 过滤与 Multi-seed 确认约定。

---

## 5. 多种子确认 + 负面经验（5b40f80）

### 5.1 `orchestration/schema.py`（+142）

- `BestRunV2`：三级置信度 `single_observation / confirmed / final` + `seed_count` /
  `mean_metrics` / `std_metrics` / `seed_ids`（替换裸 BestRun）
- `ConfirmRun`：多种子确认结果（`paired_deltas` / `win_count` / `loss_count` / `promoted`）
- `EXPERIENCE_OUTCOMES` 六分类：`positive / negative / neutral / invalid / resource_failure / inconclusive`

### 5.2 `orchestration/decision_engine.py`（+91）

- `paired_seed_comparison()`：per-seed 配对差值（positive=改善），多数种子胜且 ≥2 seed 才 promoted
- `should_require_confirmation()`：单 seed 结构改动（ARCH/LOSS/TRAINING）**必须**多种子复验；
  单 seed HPO 冲 Best 需 ≥3 seed；已有 ≥3 seed 豁免

### 5.3 `orchestration/learn.py`（+26/−10）

**触发矩阵反转**：REJECT（指标有效）**记录**为负面经验——失败实验也是信息，防止重试失败方向。
新 outcome 判定逻辑：

| 情形 | outcome |
|---|---|
| ROLLBACK 且指标有效（非 OOM） | negative |
| ROLLBACK 且指标无效 | invalid |
| ROLLBACK 且 OOM | resource_failure |
| 归因耗尽舍弃 | negative |
| REJECT 且指标有效 | negative |
| REJECT 且指标缺失 | inconclusive |
| 指标改善 | positive |
| REQUEST_HUMAN_REVIEW | **不记录**（未验证结果不污染经验库） |

### 5.4 `orchestration/context_builder.py`（+54）

- `ContextBuilder(..., phase_manager=None)` — 可注入阶段管理器
- `build_phase_context()`：把当前阶段/允许与禁止类型/冻结决策/Exit Gate 进度注入 bundle，
  **未来阶段信息被确定性排除**；阶段块插在 "本轮到读" 之前

### 5.5 `orchestration/preflight.py`（+14）

- `_check_phase_policy()`：**第一道门**——阶段不允许的实验类型直接 FAIL（phase_manager 未配置时跳过）

### 5.6 测试

- `tests/test_learn.py`：`test_reject_not_recorded` → `test_reject_now_recorded_as_negative`（断言反转）

---

## 6. M7 机制诊断系统（e049bdd + ac7adc6）

> 核心原则：**Final Metric 只是结果，不是原因**。指标告诉我们"好不好"，训练过程告诉我们"为什么"。

### 6.1 `orchestration/training_telemetry.py`（新，299 行）

结构化训练遥测数据层（Pydantic）：`LossComponents` / `GradientNormSnapshot` /
`PerLossGradientNorms` / `GradientConflict` / `UpdateRatio` / `MaskStatistics` /
`ActivationStats` / `NumericalHealth` / `StageTransition` / `ExperimentTelemetry`。
`TelemetryConfig.for_phase()` 按研究阶段配置采样密度；`build_telemetry_from_envelope()`
从 evidence 信封构建；`telemetry_sufficient_for_mechanism()` 判定机制推理所需遥测是否充足。

### 6.2 `orchestration/training_dynamics_analyzer.py`（新，543 行）

统计训练行为分类器（16 类动力学标签）：
曲线分段（early/mid/late mean、slope）、plateau 检测、振荡检测、
`classify_gradient_explosion/vanishing/overfitting/under_optimization/over_optimization/validation_rebound`、
`analyze_training_dynamics()` 汇总输出 `DynamicsAnalysis`（16 类标签：
UNDERFITTING / OVERFITTING / UNDER_OPTIMIZATION / OVER_OPTIMIZATION / LOSS_IMBALANCE /
GRADIENT_CONFLICT / GRADIENT_EXPLOSION / GRADIENT_VANISHING / PLATEAU /
VALIDATION_REBOUND / OSCILLATION / STAGE_MISMATCH / DATA_MISMATCH /
MODEL_CAPACITY_LIMIT / RESOURCE_LIMIT / UNKNOWN）。

### 6.3 `orchestration/stage_analyzer.py`（新，383 行）

NH_ILT 三阶段误差定位：`diagnose_stage1`（NN1 振幅）→ `diagnose_stage2`（NN2 相位）→
`diagnose_stage3`（S3_OPT 端到端 / BINARIZATION）；`analyze_error_propagation()` 跨阶段误差传播；
`diagnose_all_stages()` 输出 `MultiStageDiagnosis` 定位瓶颈阶段。

### 6.4 `orchestration/loss_contribution_analyzer.py`（新，286 行）

多损失项动力学分析：`analyze_loss_contributions()`（各 loss 项斜率/贡献、LossCompetition 竞争、
LossMetricAlignment 损失-指标 Pearson 对齐）、`analyze_all_stages()`。

### 6.5 `orchestration/diagnostic_gate.py`（新，290 行）

诊断完备性门：`check_diagnostic_gate()` 强制必查项清单（部分需梯度数据）、
`min_telemetry_level()`（按实验类型的最小遥测等级）、`is_blocked_by_gate()`。
诊断不完备 → 不放行推理类实验。

### 6.6 `orchestration/mechanism_memory.py`（新，257 行）

机制知识库（`memory/mechanisms.jsonl`，JSONL append-only）：
`MechanismStore.record_mechanism()`（假设登记 + evidence_for/against + 竞争解释 +
falsification_condition）、`update_confidence()`、`get_lineage()`（血统追踪）、
`query_mechanisms()`、`list_active_hypotheses()`；
模块级 `record_mechanism_from_experiment()` 从经验记录自动沉淀机制。

### 6.7 `memory/diagnostic_playbook.yaml`（新，258 行）

症状→诊断流程手册，9 类症状，各含 check 清单 / possible_causes / disambiguation 决策树：

1. `loss_not_decreasing`（梯度消失 / 欠优化 / 容量上限…）
2. `train_improving_but_val_not`（过拟合 / 损失-指标失配…）
3. `validation_plateau` 4. `epe_plateau_while_loss_improves`
5. `gradient_explosion` 6. `gradient_vanishing`
7. `seed_variance_high` 8. `dense_vs_isolated_tradeoff` 9. `binarization_failure`

### 6.8 M7 接入主循环（e049bdd）

**`orchestration/schema.py`（+151）**
- 新实验类型：`DIAGNOSTIC_EXPERIMENT`、`MECHANISM_ABLATION`
- 新决策类型：`REVISE_DIAGNOSIS`
- 新模型：`MechanismHypothesis`（含 lineage / affected_stage / affected_patterns /
  falsification_condition）、`DiagnosticState`（诊断完备性 / 主假设 / 竞争假设 / missing_evidence /
  动力学分类 / 证据质量四级）、`TRAINING_DYNAMICS_CLASSIFICATIONS` 16 标签

**`orchestration/decision_engine.py`（+31）**
- **机制闸门（0a 步，先于硬约束）**：连续 ≥3 次 `HYPERPARAMETER_SEARCH` 且无新机制认识
  → `REVISE_DIAGNOSIS`（`PARAMETER_SWEEP_WITHOUT_MECHANISM`，Phase P4 豁免）；
  推理类实验（LOSS/ARCH/TRAINING）遥测等级 <1 → `REQUEST_DIAGNOSTIC_RUN`

**`orchestration/evidence.py`（+9）**
- 扩展遥测字段契约（全部可选，缺失=信号）：`loss_component_curves` / `gradient_norms` /
  `update_ratios` / `mask_statistics` / `per_testcase_detailed`（含 pattern_type）/
  `best_epoch_info` / `stage_transitions` / `numerical_health`

**`orchestration/learn.py`（+20）**
- 新增 M7 机制字段：`mechanism` / `mechanism_evidence` / `mechanism_confidence` /
  `affected_stage` / `affected_patterns` / `diagnostic_signature` / `hypothesis_id` /
  `symptom` / `counter_evidence`

**`orchestration/context_builder.py`（+29）**
- bundle 新增 "## 9. Diagnostic Context (M7)"：活跃机制假设（conf + claim 摘要）、
  blacklist、归因预算；"本轮到读" 顺延为第 10 节并加入 `memory/diagnostic_playbook.yaml`

### 6.9 Skills 协议更新

**`skills/experiment/SKILL.md`（+44）** — M7 八步诊断协议（**必须完整执行，禁止跳过**）：

1. Observe（读 bundle + evidence + 活跃假设）
2. Characterize Dynamics（`analyze_training_dynamics()`）
3. Localize Error（`diagnose_all_stages()` 定位 NN1/NN2/S3_OPT/BINARIZATION）
4. Explain Final Metric（`analyze_loss_contributions()` 建立证据链）
5. Competing Hypotheses（≥1 主假设 + ≥1 竞争解释，各含 evidence_for/against + falsification_condition）
6. Evidence Quality（HIGH/MEDIUM/LOW/INSUFFICIENT；不足 → 设计 DIAGNOSTIC_EXPERIMENT）
7. Decide Next Scientific Question（"下一实验区分什么机制"，不是"下一参数是多少"）
8. Design Falsification（证伪实验设计）

禁止行为：final metric → 直接调参；无训练过程证据就断言"过拟合/LR 过高"；
连续 3+ 次改同一参数无新机制认识；P0–P3 未过诊断门就提 HYPERPARAMETER_SEARCH。

**`skills/reviewer/SKILL.md`（+13）** — 审查清单新增 6 项 M7 机制证据审查
（机制性证据缺失 / 相关当因果 / 无机制扫参数 / 忽略替代解释 / 无数据支撑的诊断声明 /
只看均值忽略 testcase 分布），任一失败 → `REVISE_DIAGNOSIS`（非简单 REJECT）；
连续 3+ 次扫同一参数无新机制 → `PARAMETER_SWEEP_WITHOUT_MECHANISM`（硬拒）；P4 HPO 豁免。

### 6.10 测试

- `tests/test_mechanism_diagnosis.py`（新，869 行）— M7 六模块 + 决策闸门的完整行为测试
- `tests/test_context_builder.py` — 断言放宽（bundle 章节数 <12，容纳新增 Diagnostic Context 节）

---

## 7. 状态文件

| 文件 | 改动 |
|---|---|
| `state/research_plan.yaml` | 新增六阶段计划（§4.4）；0812 提交内又重排 239 行（阶段目标/权限/Gate 细化） |
| `state/migration_report.md` | 新增 24 个历史实验迁移报告（§4.5） |
| `state/round0_diagnosis.md` | 新增 Round 0 初始诊断（SLILTBaseline 全息链路 3 个改进方向 + top-5 经验匹配） |
| `state/constitution_manifest.json` | 三个聚合 hash 随 SL_ILT 契约重算 |
| `state/protected_symbol_baseline.json` | 符号 hash 基线重录 |

---

## 8. 僵尸代码清理（提交 eccf6f3 + af32b15）

| 类别 | 文件 | 判定依据 |
|---|---|---|
| 误提交会话记录 | `sesion-20260812.txt`（12,847 行） | Claude Code 会话转录，非代码非文档 |
| 合并备份 | `constitution/evaluation_contract.yaml.upstream`、`immutable_paths.yaml.upstream`、`protected_symbols.yaml.upstream`、`domain_adapters/ai_ilt/policy.yaml.upstream`、`policies/domain/ai_ilt.yaml.upstream`（5 个） | e51ad6a 引入的合并产物，全仓无引用 |
| 一次性分析脚本 | `scripts/analyze_density.py`、`analyze_edges.py`、`deep_analyze.py`、`gen_sparse_data.py`、`augment_sparse.py`、`tc2_optim.py`、`ensemble_eval.py`（7 个） | 全树（代码/文档/会话日志）零引用，功能已被 M7 stage_analyzer / training_dynamics_analyzer 取代 |
| 过期运行时状态 | `state/.sl_ilt_deploy_fingerprint.json` | 无任何读写方，陈旧部署指纹 |
| 凭据入库 | `state/.server_config.json` | **停止 git 跟踪**（保留本机文件）；含服务器明文凭据，不应入仓库 |

`.gitignore` 相应新增：`sesion-*.txt`、`*.upstream`、`state/.server_config.json`、
`state/.sl_ilt_deploy_fingerprint.json`。

> 被删文件全部保留在 git 历史中（`e51ad6a` / `e64b010` / `ac7adc6`），可随时恢复。

---

## 9. 测试与已知问题

- 全量测试中除 2 个失败外全绿。这 2 个失败在**清理前的 dyq 原状态**（`git stash` 验证）同样失败，
  **属于预置问题，与本次改动无关**：
  1. `tests/test_watchdog.py::TestHealthy::test_healthy_no_restart` — Windows 上
     `tasklist` 进程存活探测与子进程 PID 的竞态（日志仍在写入但被判定 CRASHED）
  2. `tests/test_loop_rounds.py::TestWorktreeRollbackPath::test_round2_worktree_regression_rollback_then_idle_restart`
     — 测试夹具中临时框架的 constitution_manifest 哈希与契约文件漂移
- 未跟踪文件（未入库，供参考）：`Agent_Loop_Optimization_Report.md`（EPE 12.7→3.7 成果报告）、
  `scripts/diag_tc3.py`（TC3 三阶段误差定位诊断脚本）

---

## 10. 一句话总结

> dyq 相对 main：把评测契约整体切到 SL_ILT/MetalSet 口径并三重冻结，引入 P0–P5 阶段状态机
> 约束"何时能搜什么"，用 M7 机制诊断系统把"看指标调参"升级为"用训练过程证据证伪机制假设"，
> 用 paired-seed 多种子确认对抗 seed 过拟合，并把 REJECT 实验沉淀为负面经验防止重复失败方向。
