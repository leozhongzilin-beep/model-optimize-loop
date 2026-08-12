"""M5: decision_engine — 纯函数决策引擎 (PRD §4.3 M5 / §4.5, Spec §15)。

本模块是本项目最核心、最值得完整测试的模块。设计为纯函数：给定确定输入 → 确定 Decision。

语义（PRD §4.5 定案）：
- 接受为 run ⇔ 硬约束全过 且（主指标改善≥min_improvement 且辅指标各自 ≤standalone 上限）
  **或**（某条 trade_rule 被触发且其 allowance 覆盖所有劣化指标）。
- 交换率按**逐指标分别上限**判定（非加权总劣化）。
- `primary_floor` 绝对底线，任何 trade_rule 不得豁免。
- 被 trade_rule 接受但主指标退化的运行 → KEEP_AS_CANDIDATE（入 Pareto front，不顶 Best）。
- 单 seed 结构改动即使指标改善 → RUN_CONFIRMATION（追加确认实验）。
- L3+ 且拟晋级 Best → REQUEST_HUMAN_REVIEW（独立只读审查）。
"""

from __future__ import annotations

from typing import Any

from orchestration.schema import (
    DECISION_TYPES,
    ConfirmRun,
    Decision,
    Diagnosis,
    DiagnosticState,
    FalsificationRule,
    REASONING_TYPES,
    ResearchGoal,
    utcnow_iso,
)

# --------------------------------------------------------------------------- #
# Multi-seed confirmation gate (M4)
# --------------------------------------------------------------------------- #


def paired_seed_comparison(
    candidate_metrics: dict[int, dict[str, float]],
    incumbent_metrics: dict[int, dict[str, float]],
    primary_metric: str,
    direction: str = "minimize",
) -> ConfirmRun:
    """Compare candidate vs incumbent per-seed (paired comparison).

    Returns ConfirmRun with per-seed deltas, win/loss counts, and promotion decision.
    """
    common_seeds = set(candidate_metrics.keys()) & set(incumbent_metrics.keys())
    if not common_seeds:
        return ConfirmRun(candidate_id="", incumbent_id="",
                          paired_deltas={}, promoted=False)

    deltas: dict[int, dict[str, float]] = {}
    wins = 0
    losses = 0
    total_delta: dict[str, float] = {}

    for seed in sorted(common_seeds):
        c = candidate_metrics[seed]
        i = incumbent_metrics[seed]
        delta = {}
        for metric in c:
            if metric in i:
                sign = -1 if direction == "minimize" else 1
                delta[metric] = sign * (c[metric] - i[metric])  # positive = improvement
        deltas[seed] = delta
        if primary_metric in delta:
            if delta[primary_metric] > 0:
                wins += 1
            else:
                losses += 1

    # Aggregate mean deltas
    all_metrics = set()
    for d in deltas.values():
        all_metrics.update(d.keys())
    for m in all_metrics:
        vals = [d[m] for d in deltas.values() if m in d]
        if vals:
            total_delta[m] = sum(vals) / len(vals)

    promoted = wins > losses and wins >= 2  # need majority win with >=2 seeds

    return ConfirmRun(
        candidate_id="",
        incumbent_id="",
        seeds=list(common_seeds),
        paired_deltas=deltas,
        mean_delta=total_delta,
        win_count=wins,
        loss_count=losses,
        promoted=promoted,
    )


def should_require_confirmation(
    experiment_type: str,
    risk_level: str,
    single_seed: bool,
    existing_seed_count: int = 1,
) -> bool:
    """Determine whether a KEEP candidate requires multi-seed confirmation.

    Returns True if the experiment needs additional seed verification before
    being promoted to KEEP_AS_BEST.

    Rules:
    - Single-seed structural changes (ARCH, LOSS, TRAINING) ALWAYS require confirmation
    - Single-seed HPO that would become Best requires confirmation (>= 3 seeds)
    - Already multi-seed (>= 3) is exempt
    """
    if not single_seed:
        return False
    if existing_seed_count >= 3:
        return False
    if experiment_type in ("ARCHITECTURE_CHANGE", "LOSS_CHANGE",
                           "TRAINING_STRATEGY_CHANGE"):
        return True
    if experiment_type == "HYPERPARAMETER_SEARCH":
        return existing_seed_count < 3
    return False

MIN_DIR = "minimize"
MAX_DIR = "maximize"

# 归因预算耗尽 → 方向舍弃（O1，Q10/Q12）的 REJECT reason 唯一契约。
# 本常量是本模块产出、learn.py（负面经验记录）/ state_manager.py（预算归零）消费的
# 单一权威来源（code-review M6 MEDIUM-2：禁止三处硬编码魔数字符串漂移）。
ATTRIBUTION_EXHAUSTED_REASON = "attribution_budget_exhausted_discard"


# --------------------------------------------------------------------------- #
# 基础比较
# --------------------------------------------------------------------------- #


def relative_change(result: float, baseline: float, direction: str) -> float:
    """有符号相对变化；**正 = 改善**。

    minimize: (baseline - result)/|baseline| ; maximize: (result - baseline)/|baseline|
    baseline 为 0 或缺失时返回 0（无法判定改善）。
    """
    if baseline is None or baseline == 0:
        return 0.0
    delta = baseline - result if direction == MIN_DIR else result - baseline
    return delta / abs(baseline)


def regression(result: float, baseline: float, direction: str) -> float:
    """相对退化量（>=0；无退化 = 0）。"""
    return max(0.0, -relative_change(result, baseline, direction))


def _metric_direction(goal: ResearchGoal, name: str) -> str:
    if name == goal.primary_metric.name:
        return goal.primary_metric.direction
    for s in goal.secondary_metrics:
        if s.name == name:
            return s.direction
    return MIN_DIR


def _all_metric_names(goal: ResearchGoal) -> list[str]:
    names = [goal.primary_metric.name]
    names += [s.name for s in goal.secondary_metrics]
    return names


# --------------------------------------------------------------------------- #
# Hypothesis 层：证伪判定
# --------------------------------------------------------------------------- #


def evaluate_falsification(
    rules: list[FalsificationRule],
    result: dict[str, float],
    baseline: dict[str, float],
) -> str:
    """返回 CONFIRMED / FALSIFIED。结构化规则见 schema.FalsificationRule。

    任一条规则触发即证伪（FALSIFIED）。
    """
    for rule in rules:
        if rule.metric not in result:
            continue
        r = result[rule.metric]
        b = baseline.get(rule.metric, 0.0)
        chg = relative_change(r, b, MIN_DIR)  # 主指标方向视为 minimize 的相对改善
        if rule.condition == "relative_improve_lt":
            if chg < (rule.value or 0.0):
                return "FALSIFIED"
        elif rule.condition == "relative_regress_gt":
            if chg < -(rule.value or 0.0):
                return "FALSIFIED"
        elif rule.condition == "absolute_exceed":
            if r > (rule.value or 0.0):
                return "FALSIFIED"
    return "CONFIRMED"


# --------------------------------------------------------------------------- #
# Project 层：metric policy
# --------------------------------------------------------------------------- #


def check_hard_constraints(result: dict[str, float], goal: ResearchGoal) -> list[str]:
    violations = []
    for hc in goal.hard_constraints:
        v = result.get(hc.name)
        if v is not None and v > hc.max:
            violations.append(f"{hc.name}:{v}>{hc.max}")
    return violations


def primary_floor_violated(result: dict[str, float], goal: ResearchGoal) -> list[str]:
    violations = []
    for name, floor in goal.primary_floor.items():
        v = result.get(name)
        if v is None:
            continue
        direction = _metric_direction(goal, name)
        if direction == MIN_DIR and v > floor:
            violations.append(f"{name}:{v}>{floor}")
        elif direction == MAX_DIR and v < floor:
            violations.append(f"{name}:{v}<{floor}")
    return violations


def _find_covering_trade_rule(
    result: dict[str, float],
    baseline: dict[str, float],
    goal: ResearchGoal,
    all_regressed: dict[str, float],
):
    """返回第一条「触发 且 allowance 覆盖全部劣化指标」的 trade_rule（无 → None）。

    修复（原 _trade_rule_triggered）：原实现返回第一条被触发的规则即停——若它的
    allowance 覆盖不了全部劣化指标，后续即使有允许集更宽的规则也被遮蔽 → 误拒。
    现改为：触发 + 覆盖两者都满足才返回，保证靠后的宽允许规则能参与判定。
    """
    for rule in goal.trade_rules:
        trig = rule.trigger
        metrics = trig.metric if isinstance(trig.metric, list) else [trig.metric]
        triggered = any(
            m in result
            and m in baseline
            and relative_change(result[m], baseline[m], _metric_direction(goal, m))
            >= trig.improve_at_least
            for m in metrics
        )
        if not triggered:
            continue
        allow = rule.allow.regress
        if all(name in allow and reg <= allow[name] for name, reg in all_regressed.items()):
            return rule
    return None


def _beats(result: dict[str, float], best: dict[str, float], goal: ResearchGoal) -> bool:
    """lexicographic: 主指标严格更优；主指标持平则比次指标顺序。"""
    primary = goal.primary_metric
    r = result.get(primary.name)
    b = best.get(primary.name)
    if r is None or b is None:
        return False
    if relative_change(r, b, primary.direction) > 0:
        return True
    if relative_change(r, b, primary.direction) < 0:
        return False
    # 主指标持平 → 次指标依次比较
    for s in goal.secondary_metrics:
        r2, b2 = result.get(s.name), best.get(s.name)
        if r2 is None or b2 is None:
            continue
        chg = relative_change(r2, b2, s.direction)
        if chg > 0:
            return True
        if chg < 0:
            return False
    return False


def _any_secondary_improved(result: dict[str, float], baseline: dict[str, float], goal: ResearchGoal) -> bool:
    """任一副指标相对 baseline 改善（相对变化 > 0）。Q20 REVISION_PACKAGE 晋级判据。"""
    for s in goal.secondary_metrics:
        r, b = result.get(s.name), baseline.get(s.name)
        if r is not None and b is not None and relative_change(r, b, s.direction) > 0:
            return True
    return False


def primary_target_reached(result: dict[str, float], goal: ResearchGoal) -> bool:
    t = goal.primary_metric.target
    if t is None:
        return False
    v = result.get(goal.primary_metric.name)
    if v is None:
        return False
    return v <= t if goal.primary_metric.direction == MIN_DIR else v >= t


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #

# 运行失败状态 → 自动回滚（Spec §10.4：结果不可解析/崩溃/超时/OOM）
RUN_FAILED_STATUSES = {"CRASHED", "TIMEOUT", "OOM", "NAN", "INVALID", "FAILED"}


def evaluate(
    *,
    result: dict[str, float],
    baseline: dict[str, float],
    goal: ResearchGoal,
    experiment_id: str,
    best: dict[str, float] | None = None,
    hypothesis_rules: list[FalsificationRule] | None = None,
    single_seed: bool = False,
    experiment_type: str | None = None,
    risk_level: str | None = None,
    run_status: str | None = None,
    diagnosis: Diagnosis | None = None,
    attribution_rounds: int = 0,
    is_revision: bool = False,
    root_direction: str | None = None,
    seed_noise_band: float = 0.02,
    max_attribution_rounds: int = 3,
    # M7: Mechanism diagnosis
    diagnostic_state: Any | None = None,
    telemetry_level: int = -1,
    envelope: dict[str, Any] | None = None,
    has_mechanism_hypothesis: bool = False,
    consecutive_param_sweeps: int = 0,
    current_phase: str = "P0",
) -> Decision:
    """单轮实验决策（纯函数）。

    参数：
      result  当前实验结果指标 {name: value}
      baseline 父实验/基线指标（相对改善的参照）
      goal    当前 ResearchGoal（metric_policy / trade_rules / primary_floor）
      experiment_id  当前实验 ID（写入 Decision，保证审计链完整）
      best    当前 Best Run 指标（决定 KEEP_AS_BEST vs KEEP_AS_CANDIDATE；None 表示无 Best）
      hypothesis_rules 结构化证伪规则（决定 hypothesis_outcome）
      single_seed  本次是否单 seed（结构改动单 seed → RUN_CONFIRMATION）
      experiment_type / risk_level  用于确认实验与晋级审查判定
      run_status  运行状态（CRASHED/TIMEOUT/OOM/NAN/INVALID → 自动 ROLLBACK）
      diagnosis  归因引擎产出（M3 介入：仅"主指标退化"分支消费）
      attribution_rounds  本方向已消耗的归因轮次（M3 预算，与 max_attribution_rounds 比对）
      is_revision  本次是否为 REVISION_PACKAGE 对策实验（Q20 晋级判定前置）
      root_direction  被归因方向标识（写入 REVISION_PACKAGE next_experiment，供 state_manager
        按方向独立记账）。**生产调用方必须传入方向级唯一标识**（如计划方向 id / 根实验 lineage）；
        缺省按 failure_mode 派生（`f"{fm}_revision"`）仅为直接调用提供退化默认——若两个不同方向
        均判同一 failure_mode 且都走缺省，将共享归因预算（MEDIUM-4，调度层接线时须显式传入）。
      seed_noise_band  主指标退化噪声带（Q20 晋级判据 & 归因门槛）
      max_attribution_rounds  归因预算上限（Q10，默认 3）

    回滚语义（grill-me 定案 + M3 归因介入 Q14/Q20）：
      - 运行失败 → ROLLBACK（无有效指标）
      - 主指标越过 primary_floor → ROLLBACK（绝对底线，无豁免）
      - 主指标明确恶化（相对变化 ≤ -min_improvement）且无 trade_rule 豁免 → ROLLBACK
        · 带 diagnosis 时按 failure_mode 路由：OVERFITTING/PATTERN_REGRESSION（预算未满）
          → ROLLBACK + next_experiment=REVISION_PACKAGE；SEED_NOISE → RUN_CONFIRMATION；
          INSUFFICIENT_EVIDENCE → REQUEST_HUMAN_REVIEW；预算耗尽 → REJECT（方向舍弃 O1）；
          UNKNOWN/无 diagnosis → 原 ROLLBACK（转 LLM 判断，不生成 revision 包）
      - 无收益但无害（持平/微小波动）→ REJECT；REJECT 不触发归因、不生成 revision
      - REVISION_PACKAGE 晋级（Q20）：is_revision 且主指标相对变化 > -seed_noise_band
        且任一副指标改善 → KEEP_AS_BEST（仅限 revision）
    """
    evidence: list[str] = []

    # 0) 运行失败 → 自动回滚（结果不可解析/进程崩溃/超时/OOM）
    if run_status in RUN_FAILED_STATUSES:
        return Decision(
            experiment_id=experiment_id,
            decision="ROLLBACK",
            reason="run_failed_auto_rollback",
            evidence=[f"run_status={run_status}", "无有效指标可判定 → 自动回滚 (Spec §10.4)"],
            created_at=utcnow_iso(),
        )

    # 0a) M7: Diagnostic Gate — block parameter scans without mechanism evidence
    mechanism_decision = None
    if experiment_type is not None and current_phase not in ("P4",):
        # Check parameter sweep without mechanism
        if consecutive_param_sweeps >= 3 and experiment_type == "HYPERPARAMETER_SEARCH":
            if not has_mechanism_hypothesis:
                return Decision(
                    experiment_id=experiment_id,
                    decision="REVISE_DIAGNOSIS",
                    reason="PARAMETER_SWEEP_WITHOUT_MECHANISM",
                    evidence=[
                        f"连续 {consecutive_param_sweeps} 次 HYPERPARAMETER_SEARCH 无新机制认识",
                        "禁止在无机制理解情况下连续扫参数（Phase P4 例外）",
                    ],
                    mechanism_decision="REVISE_DIAGNOSIS",
                    created_at=utcnow_iso(),
                )

        # Check telemetry sufficiency for reasoning-type experiments
        if experiment_type in REASONING_TYPES and telemetry_level < 1:
            mechanism_decision = "REQUEST_DIAGNOSTIC_RUN"

    # 1) 硬约束
    hv = check_hard_constraints(result, goal)
    if hv:
        return Decision(
            experiment_id=experiment_id,
            decision="REJECT",
            reason="hard_constraints_violated",
            evidence=[f"硬约束超限: {', '.join(hv)}"],
            created_at=utcnow_iso(),
        )

    # 2) primary_floor（绝对底线，无豁免 → 回滚）
    pf = primary_floor_violated(result, goal)
    if pf:
        return Decision(
            experiment_id=experiment_id,
            decision="ROLLBACK",
            reason="primary_floor_exceeded_rollback",
            evidence=[f"主指标越过绝对底线: {', '.join(pf)}", "primary_floor 无豁免 → 自动回滚"],
            created_at=utcnow_iso(),
        )

    # 3) hypothesis 层
    outcome = "UNDETERMINED"
    if hypothesis_rules:
        outcome = evaluate_falsification(hypothesis_rules, result, baseline)

    # 4) project 层
    primary = goal.primary_metric
    prim_r = result.get(primary.name)
    prim_b = baseline.get(primary.name)
    if prim_r is None or prim_b is None:
        return Decision(
            experiment_id=experiment_id,
            decision="REJECT",
            reason="missing_primary_metric",
            evidence=[f"主指标 {primary.name} 缺失或 baseline 缺失"],
            created_at=utcnow_iso(),
        )

    prim_chg = relative_change(prim_r, prim_b, primary.direction)
    improved = prim_chg >= primary.min_improvement
    evidence.append(f"{primary.name}: {prim_b} -> {prim_r} (rel {prim_chg:+.3f})")

    # 次指标 standalone 检查（仅主指标改善时判定）
    secondary_ok = True
    for s in goal.secondary_metrics:
        r, b = result.get(s.name), baseline.get(s.name)
        if r is None or b is None:
            continue
        reg = regression(r, b, s.direction)
        evidence.append(f"{s.name}: {b} -> {r} (regression {reg:.3f})")
        if reg > s.max_standalone_regress:
            secondary_ok = False

    # 全部劣化指标（trade_rule 覆盖判定用）
    all_regressed: dict[str, float] = {}
    for name in _all_metric_names(goal):
        if name in result and name in baseline:
            reg = regression(result[name], baseline[name], _metric_direction(goal, name))
            if reg > 0:
                all_regressed[name] = reg

    # trade_rules: 选第一条「触发 + 覆盖全部劣化指标」的规则（覆盖判定已内聚到选择函数）
    rule = _find_covering_trade_rule(result, baseline, goal, all_regressed)

    accepted = False
    keep_as_best = False
    accept_reason = ""

    if improved and secondary_ok:
        accepted = True
        keep_as_best = True
        accept_reason = "primary_improved_and_secondary_ok"
    elif rule is not None:
        accepted = True
        keep_as_best = prim_chg >= 0  # 主指标退化 → 仅 candidate
        accept_reason = f"trade_rule:{rule.id}"

    # 5) 判定
    if not accepted:
        # M3 归因介入（Q14）：SEED_NOISE 在退化门槛前路由 —— 小回归（噪声带内）→ 补 seed 确认，
        # 不撤销改动、不生成 revision（Q18/Q21；确认实验不消耗归因预算）。置于硬退化分支之前，
        # 使默认配置（seed_noise_band == min_improvement）下 M2 的 SEED_NOISE 分类可达（HIGH-2）。
        if diagnosis is not None and diagnosis.failure_mode == "SEED_NOISE" and prim_chg < 0:
            return Decision(
                experiment_id=experiment_id,
                decision="RUN_CONFIRMATION",
                reason="seed_noise_confirmation_run",
                evidence=[*evidence, "failure_mode=SEED_NOISE", "退化在噪声带内 → 补 seed 确认"],
                hypothesis_outcome=outcome,
                next_experiment={"type": "CONFIRMATION_RUN", "seeds": [2026, 2027, 2028]},
                created_at=utcnow_iso(),
            )
        # M4 决策修正：主指标明显恶化（相对变化 ≤ -min_improvement）且无 trade_rule 豁免
        # → ROLLBACK，先于证伪 REJECT 判定（证伪 + 恶化也应回滚，不再被 REJECT 短路）。
        if prim_chg < -primary.min_improvement:
            # M3 归因介入（Q14）：仅此分支消费 diagnosis。REJECT（持平/微动）不触发归因。
            if diagnosis is not None:
                fm = diagnosis.failure_mode
                # 预算耗尽 → 方向舍弃（O1），分类命中也不再生成 revision 包
                if attribution_rounds >= max_attribution_rounds:
                    return Decision(
                        experiment_id=experiment_id,
                        decision="REJECT",
                        reason=ATTRIBUTION_EXHAUSTED_REASON,
                        evidence=[*evidence, f"failure_mode={fm}",
                                  f"attribution_rounds={attribution_rounds} >= max={max_attribution_rounds}"],
                        hypothesis_outcome=outcome,
                        created_at=utcnow_iso(),
                    )
                # OVERFITTING / PATTERN_REGRESSION → 方向级对策实验包（REVISION_PACKAGE，Q8 R-B）
                if fm in {"OVERFITTING", "PATTERN_REGRESSION"}:
                    rev_dir = root_direction or f"{fm.lower()}_revision"
                    return Decision(
                        experiment_id=experiment_id,
                        decision="ROLLBACK",
                        reason="primary_regressed_rollback",
                        evidence=[*evidence, f"failure_mode={fm}",
                                  f"attribution_rounds={attribution_rounds}"],
                        hypothesis_outcome=outcome,
                        next_experiment={
                            "type": "REVISION_PACKAGE",
                            "is_revision": True,
                            "exploratory": True,
                            "root_direction": rev_dir,
                            "failure_mode": fm,
                            "attribution_round": attribution_rounds + 1,
                            "max_attribution_rounds": max_attribution_rounds,
                            "focus": "single_primary_hypothesis",  # Q20 对策聚焦单主假设
                        },
                        created_at=utcnow_iso(),
                    )
                # INSUFFICIENT_EVIDENCE → 方法层缺证据转人工（Q21；采集层失败由调度层自动补跑，不在此层）
                if fm == "INSUFFICIENT_EVIDENCE":
                    return Decision(
                        experiment_id=experiment_id,
                        decision="REQUEST_HUMAN_REVIEW",
                        reason="insufficient_evidence_requires_human",
                        evidence=[*evidence, "信封缺关键字段 → 方法层转人工"],
                        hypothesis_outcome=outcome,
                        next_experiment={"action": "human_review_insufficient_evidence"},
                        created_at=utcnow_iso(),
                    )
                # UNKNOWN：无确定性失败模式 → 转 LLM 判断。普通 ROLLBACK，不生成 revision 包。
            return Decision(
                experiment_id=experiment_id,
                decision="ROLLBACK",
                reason="primary_regressed_rollback",
                evidence=evidence,
                hypothesis_outcome=outcome,
                created_at=utcnow_iso(),
            )
        if outcome == "FALSIFIED":
            return Decision(
                experiment_id=experiment_id,
                decision="REJECT",
                reason="hypothesis_falsified",
                evidence=evidence,
                hypothesis_outcome="FALSIFIED",
                created_at=utcnow_iso(),
            )
        # Q20：REVISION_PACKAGE 晋级（仅限 revision）——主指标未真退化（相对变化 > -噪声带）
        # 且任一副指标改善 → 对策实验有效结果晋级 Best，不被特殊降级。
        # HIGH-1 修复：与接受路径一致，不越过既有 best——未击败 → KEEP_AS_CANDIDATE，
        # 避免 best_run 被主指标更差的对策结果静默覆盖。
        # LOW-7 约定：REVISION_PACKAGE 由 Q20 定为 L2 多 seed，故本分支不重复走单 seed 确认/
        # L3/L4 晋级审查门（风险分级与 seed 验证由策略保证，调度层接线时须落实）。
        if is_revision and prim_chg > -seed_noise_band and _any_secondary_improved(result, baseline, goal):
            if best is not None and not _beats(result, best, goal):
                return Decision(
                    experiment_id=experiment_id,
                    decision="KEEP_AS_CANDIDATE",
                    reason="revision_secondary_improved_within_noise_band; not_beating_best_kept_as_candidate",
                    evidence=[*evidence, "is_revision=True",
                              f"primary_relative={prim_chg:+.3f} > -seed_noise_band={-seed_noise_band}",
                              "任一副指标改善", "未击败既有 best → 保留为 candidate"],
                    hypothesis_outcome=outcome,
                    created_at=utcnow_iso(),
                )
            return Decision(
                experiment_id=experiment_id,
                decision="KEEP_AS_BEST",
                reason="revision_secondary_improved_within_noise_band",
                evidence=[*evidence, "is_revision=True",
                          f"primary_relative={prim_chg:+.3f} > -seed_noise_band={-seed_noise_band}",
                          "任一副指标改善"],
                hypothesis_outcome=outcome,
                created_at=utcnow_iso(),
            )
        return Decision(
            experiment_id=experiment_id,
            decision="REJECT",
            reason="no_improvement_or_trade",
            evidence=evidence,
            hypothesis_outcome=outcome,
            created_at=utcnow_iso(),
        )

    # 指标改善但假设被证伪（异常）→ 不晋级，标记 REJECT，转人工
    if outcome == "FALSIFIED":
        return Decision(
            experiment_id=experiment_id,
            decision="REQUEST_HUMAN_REVIEW",
            reason="metrics_improved_but_hypothesis_falsified",
            evidence=evidence,
            hypothesis_outcome="FALSIFIED",
            next_experiment={"action": "human_review_inconsistency"},
            created_at=utcnow_iso(),
        )

    hypothesis_outcome = outcome if outcome != "UNDETERMINED" else None

    # 单 seed 结构改动 → 确认实验
    reasoning = experiment_type in {"LOSS_CHANGE", "ARCHITECTURE_CHANGE", "TRAINING_STRATEGY_CHANGE"}
    if single_seed and reasoning:
        return Decision(
            experiment_id=experiment_id,
            decision="RUN_CONFIRMATION",
            reason="single_seed_structural_change_requires_confirmation",
            evidence=evidence,
            hypothesis_outcome=hypothesis_outcome,
            next_experiment={"type": "CONFIRMATION_RUN", "seeds": [2026, 2027, 2028]},
            created_at=utcnow_iso(),
        )

    if keep_as_best:
        beats = best is None or _beats(result, best, goal)
        if not beats:
            return Decision(
                experiment_id=experiment_id,
                decision="KEEP_AS_CANDIDATE",
                reason="improved_over_baseline_but_not_best",
                evidence=evidence,
                hypothesis_outcome=hypothesis_outcome,
                created_at=utcnow_iso(),
            )
        # L3+/L4 晋级需独立审查
        if risk_level in {"L3", "L4"}:
            return Decision(
                experiment_id=experiment_id,
                decision="REQUEST_HUMAN_REVIEW",
                reason="promotion_requires_independent_review",
                evidence=evidence,
                hypothesis_outcome=hypothesis_outcome,
                next_experiment={"action": "dispatch_readonly_reviewer", "promotion": True},
                created_at=utcnow_iso(),
            )
        return Decision(
            experiment_id=experiment_id,
            decision="KEEP_AS_BEST",
            reason=accept_reason,
            evidence=evidence,
            hypothesis_outcome=hypothesis_outcome,
            created_at=utcnow_iso(),
        )

    # 主指标退化但被 trade_rule 接受 → Pareto candidate
    return Decision(
        experiment_id=experiment_id,
        decision="KEEP_AS_CANDIDATE",
        reason=accept_reason + "; primary_regressed_kept_as_candidate",
        evidence=evidence,
        hypothesis_outcome=hypothesis_outcome,
        created_at=utcnow_iso(),
    )


def evaluate_stop(
    *,
    goal: ResearchGoal,
    result: dict[str, float] | None = None,
    iterations_used: int = 0,
    gpu_hours_used: float = 0.0,
    no_improvement_rounds: int = 0,
) -> str | None:
    """循环级终止判定。返回 DECISION_TYPES 中的 STOP_* 或 None（继续）。

    - 目标达成 → STOP_TARGET_REACHED
    - 迭代 / GPU 预算 / 连续无改善 → STOP_BUDGET_EXHAUSTED
    """
    if result is not None and primary_target_reached(result, goal):
        return "STOP_TARGET_REACHED"
    if iterations_used >= goal.constraints.max_iterations:
        return "STOP_BUDGET_EXHAUSTED"
    if gpu_hours_used >= goal.constraints.max_gpu_hours:
        return "STOP_BUDGET_EXHAUSTED"
    if no_improvement_rounds >= goal.stop_policy.no_improvement_rounds:
        return "STOP_BUDGET_EXHAUSTED"
    return None


# 便捷：将 goal 的指标策略导出为 envelope 使用的 dict
def metric_policy_dict(goal: ResearchGoal) -> dict[str, Any]:
    return {
        "primary": goal.primary_metric.model_dump(mode="json"),
        "secondary": [s.model_dump(mode="json") for s in goal.secondary_metrics],
        "trade_rules": [t.model_dump(mode="json") for t in goal.trade_rules],
        "hard_constraints": [h.model_dump(mode="json") for h in goal.hard_constraints],
        "primary_floor": goal.primary_floor,
    }


__all__ = [
    "relative_change",
    "regression",
    "evaluate_falsification",
    "check_hard_constraints",
    "primary_floor_violated",
    "evaluate",
    "evaluate_stop",
    "metric_policy_dict",
    "primary_target_reached",
    "DECISION_TYPES",
]
