# Loop 模拟验证实验设计（两轮循环 + 路径矩阵）

> 日期：2026-08-05　状态：已批准
> 目标：验证 loop 编排链是否符合预期——所有训练环节不真实执行，模拟其输出，逐环节断言下一环节正确执行，直到第 3 轮 `LOAD_CONTEXT` 成功启动（即循环已完整跑通第 2 轮）。

## 1. 背景

Loop 当前**没有可执行 driver**：`skills/experiment/SKILL.md` 描述 19 步协议，编排模块（`runner` / `metric_parser` / `decision_engine` / `state_manager` / `context_builder` / `registry`）各自可独立调用，但「一轮」的接线只存在于协议文字与 `tests/test_pipeline.py` 的单轮手工接线中。

现有 `test_pipeline.py` 已验证单轮 happy path（KEEP_AS_BEST）与 rollback path，但：
- 只跑一轮，未验证「循环」本身（第 2 轮、第 3 轮启动、跨轮状态推进）；
- 未覆盖 REJECT / STOP 决策路径的端到端链路；
- 决策后 `research_state.json` 从不推进（见 §4 关键发现）。

本实验交付一个**两轮循环 + 路径矩阵**的 pytest 集成测试，训练全部用假脚本模拟。

## 2. 交付物

| 文件 | 类型 | 内容 |
|---|---|---|
| `orchestration/state_manager.py` | 改（唯一生产改动） | 新增 `apply_decision(decision, result, goal, duration_s=0.0, single_seed=False) -> ResearchState` |
| `tests/test_state_manager.py` | 改 | `apply_decision` 单元测试 |
| `tests/loop_harness.py` | 新 | `RoundDriver` + 假训练脚本生成 |
| `tests/test_loop_rounds.py` | 新 | 主用例 + 路径矩阵 |

## 3. 验证目标与机制

**验证机制**：模拟上一环节输出 → 断言下一环节正确执行。链路：

```
假训练脚本(stdout)
  → metric_parser     断言解析出预期 EPE/L2/PVB
  → registry          断言记账（experiments/metrics/decisions/events.jsonl）
  → decision_engine   断言决策类型 + reason
  → state_manager     断言 research_state.json 推进（best_run/iterations/no_improvement）
  → context_builder   断言新 bundle 反映上轮结果
  → 状态机            断言 NEXT_LOOP → LOAD_CONTEXT 合法
  → 第 3 轮 LOAD_CONTEXT 启动（循环跑通）
```

**成功判据**：第 1 轮 KEEP_AS_BEST → Best 落库；第 2 轮决策正确；第 3 轮 `LOAD_CONTEXT` 状态转换成功且新 bundle 含前两轮实验记录。

## 4. 关键发现（设计依据）：UPDATE_STATE 无实现

全量 grep 确认：`best_run` / `iterations_used` / `no_improvement_rounds` / `current_experiment_id` 在 orchestration 模块中**只被读**（`context_builder` 渲染 bundle、`decision_engine.evaluate_stop` 作入参），**无任何生产模块写回 `research_state.json`**。

- `state_manager` 仅有 `add_blacklist` / `transition`（后者只写 `active_run.json`）；
- `registry.no_improvement_rounds()` 从 decisions 表计算，但不同步写回 state 文件；
- 现有 `test_pipeline.py` 决策后也只推进 `active_run.json`，`best_run` 恒为 null。

**后果**：按真实 loop 路径跑，第 2 轮 bundle 的 Best 仍为「无」、预算计数仍为 0——循环在状态层面未真正前进。协议第 18 步「`state_manager` 更新」无代码支撑。

**定案**：本实验作为 RED 暴露此缺口，交付物包含最小生产补充 `StateManager.apply_decision()`（§5）。

## 5. `apply_decision` 语义（补缺口）

```python
def apply_decision(self, decision, result, goal, duration_s=0.0, single_seed=False) -> ResearchState:
    """决策后推进 research_state.json：best_run / iterations_used /
    no_improvement_rounds / current_experiment_id / gpu_hours_used / last_decision。"""
    state = self.load_state()
    state.iterations_used += 1
    state.gpu_hours_used += duration_s / 3600
    if decision.decision == "KEEP_AS_BEST":
        state.best_run = BestRun(
            experiment_id=decision.experiment_id,
            metrics={k: v for k, v in result.items() if isinstance(v, (int, float))},
            single_seed=single_seed,
        )
    state.no_improvement_rounds = (
        0 if decision.decision == "KEEP_AS_BEST" else state.no_improvement_rounds + 1
    )
    state.current_experiment_id = decision.experiment_id
    state.last_decision = decision.model_dump(mode="json")
    self.save_state(state)
    return state
```

**定案语义**：
- `iterations_used`：每轮 **+1，成败都算**（失败/回滚轮也消耗了预算与轮次）；
- `no_improvement_rounds`：KEEP_AS_BEST 归零，否则 +1——与 `registry.no_improvement_rounds()`（连续非 KEEP_AS_BEST）语义一致；
- `best_run`：仅 KEEP_AS_BEST 更新；KEEP_AS_CANDIDATE 不顶 Best；
- `gpu_hours_used`：由 `result.duration_s`（RunResult）换算累加（假脚本 ~0.05s，趋近于 0）。

## 6. RoundDriver 与假训练脚本

### 假脚本（模拟训练输出）

一次性写入 `tmp_domain/dev/train_fake.py`，从命令行参数读指标——每轮只换 `command_args`，不重写文件：

```python
# dev/train_fake.py —— 被真实 subprocess 执行，打印 LithoBench 标准评测行
import argparse
p = argparse.ArgumentParser()
p.add_argument("--epe", type=float, required=True)
p.add_argument("--l2", type=float, default=10000.0)
p.add_argument("--pvb", type=float, default=200.0)
args = p.parse_args()
print(f"[Initialized]: L2 {args.l2:.0f}; PVBand {args.pvb:.0f}; "
      f"EPE {args.epe}; Runtime: 0.42s; Shots: 10")
```

### RoundDriver.run_one_round 机械链（每步内嵌断言）

```python
@dataclass
class RoundOutcome:
    plan: ExperimentPlan
    result: RunResult
    metrics: dict
    decision: Decision
    state: ResearchState   # 本轮后的 research_state
    bundle: str            # 本轮后重生成的 bundle 文本

class RoundDriver:
    def __init__(self, framework_root, domain_root, goal): ...
    def run_one_round(self, *, plan, scripted_metrics, baseline, best,
                      hypothesis_rules=None) -> RoundOutcome:
        # 1. approval_gate.check(plan)          → assert "approved"
        # 2. policy_engine.load(goal, risk)     → assert envelope 允许该 risk
        # 3. preflight.run(plan, changed_files) → assert approved_to_run is True
        # 4. Runner(parse_metrics=parse_stdout, registry).run(spec)
        #      spec.command_args = [f"--epe", str(scripted_metrics["EPE"]), ...]
        #    → assert result.status == "COMPLETED"
        #      assert result.metrics["EPE"] == scripted_metrics["EPE"]
        # 5. reg.insert_experiment / insert_metrics / insert_resource_usage / insert_decision
        # 6. d = decision_engine.evaluate(result.metrics, baseline, goal,
        #         best=best, experiment_type=plan.type, risk_level=plan.risk_level,
        #         run_status=result.status, hypothesis_rules=...)
        # 7. if d.decision in {KEEP_AS_BEST, KEEP_AS_CANDIDATE}:
        #        learn(candidate, result.metrics, baseline, d, goal, registry,
        #              experience_file=tmp_framework/"memory"/"experience.jsonl")
        # 8. sm.apply_decision(d, result.metrics, goal,
        #      duration_s=result.duration_s, single_seed=True)
        # 8.5 循环级终止判定：
        #     stop = evaluate_stop(goal, result=result.metrics,
        #             iterations_used=state.iterations_used,
        #             no_improvement_rounds=state.no_improvement_rounds)
        #     stop 非 None → 返回 RoundOutcome(..., stop=stop)，跳过 NEXT_LOOP（循环终止）
        # 9. ROLLBACK 分支：
        #      RollbackExecutor(...).execute(...) → assert ROLLED_BACK
        #      sm.transition("ROLLBACK", "IDLE")
        #    否则机械路径：
        #      RUN_EVALUATION→ANALYZE_RESULTS→POST_RUN_REVIEW→DECIDE→WRITE_MEMORY→UPDATE_STATE→NEXT_LOOP
        # 10. state = sm.load_state()
        #     md = cb.build(goal=goal, state=state, recent_experiments=reg.recent_experiments(5))
        #     cb.write_bundle(md)
        # 11. return RoundOutcome(...)
```

**关键点**：除 `apply_decision` 外的编排逻辑全部在测试侧（用户定案：测试侧驱动）。`preflight` / `runner` / `parser` / `registry` / `decision_engine` / `state_manager` / `context_builder` 均为生产代码真实执行——只有「训练内容」被假脚本替代。

## 7. 场景矩阵

指标方向：EPE minimize；goal baseline = {EPE: 10.4, L2: 42364, PVB: 44715}；`min_improvement` = 0.02。

| 用例 | round1 | round2 | 核心断言 |
|---|---|---|---|
| **主用例** | EPE 10.4→9.8（rel +5.8% ≥ 2%）→ KEEP_AS_BEST | EPE 9.8→9.5（rel +3.1% ≥ 2%）→ KEEP_AS_BEST | best_run=round2、iterations_used=2、第 3 轮 `LOAD_CONTEXT` 启动、bundle 含 2 条最近实验、events.jsonl 有 2×runner 事件 |
| REJECT | → KEEP_AS_BEST | EPE 9.8→9.9（rel −1.0%，> −2% 不明确恶化）→ REJECT | no_improvement_rounds=1、best 保持 round1、第 3 轮仍启动 |
| ROLLBACK | → KEEP_AS_BEST | EPE 9.8→11.0（rel −12% ≤ −2%）→ ROLLBACK | RollbackExecutor 撤销 git 改动、state→IDLE、IDLE→NEXT_LOOP 可重启 |
| STOP | → KEEP_AS_BEST | `max_iterations=2` 已耗尽 | `evaluate_stop` 返回 STOP_BUDGET_EXHAUSTED、断言无第 3 轮 |

- 两轮均用 `HYPERPARAMETER_SEARCH`（L1，单 seed 不触发 RUN_CONFIRMATION，决策保持干净）；
- round1 的 `best` 传 None（无 Best），round2 的 `baseline` 传 round1 的 metrics、`best` 传 round1 metrics；
- hard_constraints（runtime_ms / peak_memory_gb）在脚本化 metrics 中不出现 → `check_hard_constraints` 不触发（该行为已有单测覆盖）。

## 8. 副作用防护（用户要求：执行后回退所有 loop 自动学习内容）

**原则**：测试对真实框架零副作用；loop 自动学习的内容（experience.jsonl / episodic 记忆 / registry / research_state）全部只存在于临时树，测试结束后随 tmp 目录自动丢弃。

三层落实：
1. **钉死临时路径**：`RoundDriver` 内所有写入显式传 `tmp_framework` 路径——`Registry(tmp_framework/"registry")`、`StateManager(tmp_framework/"state")`、`ContextBuilder(tmp_framework, domain_repo_root=tmp_domain)`、`learn(experience_file=tmp_framework/"memory"/"experience.jsonl")`、`Runner(registry=tmp_reg)`（events.jsonl 写临时树）、`RollbackExecutor(tmp_framework, domain_repo_root=tmp_domain)`。禁止任何默认落到仓库根的调用。
2. **快照断言（证明未污染）**：fixture 在测试前对真实框架 `state/`、`registry/`、`memory/`（若存在）递归快照 `{rel_path: sha256}`；测试后断言逐字节不变。任一代码路径意外写真实框架 → 断言失败。
3. **事件审计核对**：主用例断言临时 `events.jsonl` 每轮至少含 1 条 runner 事件（role=runner），证明审计链在隔离环境内完整。

## 9. 明确不覆盖（范围边界）

- LLM 推理步骤（协议 1–6 步：Observe / Diagnose / Plan / Hypothesis）——由测试提供 `plan` 作为 agent 替身；
- RUN_CONFIRMATION（单 seed 结构改动）与 hypothesis 证伪路径——属「+异常」扩展档，本实验不做；
- 训练失败自动回滚（NAN/CRASH/OOM→自动 ROLLBACK）——已有 `decision_engine` 单测覆盖，不做端到端；
- watchdog / worktree / 人工审批 / ssh backend；
- 真实 GPU 训练与评测契约 hash 校验。

## 10. 测试卫生

- 全部走 `tmp_framework` / `tmp_domain` 临时树，每测试独立 tmp 目录，无状态泄漏；
- ROLLBACK 用例需 `git init` `tmp_domain` + baseline commit（现有 test_pipeline 已示范）；
- 假脚本写入 `tmp_domain/dev/`（immutable_paths 允许写 `**/dev/**`），不触碰受保护路径。

## 11. 实施顺序

1. `StateManager.apply_decision()` + 单测（GREEN 前置：先让循环有状态推进能力）；
2. `tests/loop_harness.py`（RoundDriver + 假脚本）；
3. `tests/test_loop_rounds.py` 主用例（2×KEEP_AS_BEST + 第 3 轮 LOAD_CONTEXT）；
4. 矩阵用例 REJECT / ROLLBACK / STOP；
5. 副作用快照 fixture + 全量 `pytest tests/` 回归。
