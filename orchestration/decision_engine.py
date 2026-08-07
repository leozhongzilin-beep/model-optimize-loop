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
    Decision,
    FalsificationRule,
    ResearchGoal,
    utcnow_iso,
)

MIN_DIR = "minimize"
MAX_DIR = "maximize"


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

    回滚语义（grill-me 定案）：
      - 运行失败 → ROLLBACK（无有效指标）
      - 主指标越过 primary_floor → ROLLBACK（绝对底线，无豁免）
      - 主指标明确恶化（相对变化 ≤ -min_improvement）且无 trade_rule 豁免 → ROLLBACK
      - 无收益但无害（持平/微小波动/主指标改善但次指标超限）→ REJECT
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
        # M4 决策修正：主指标明显恶化（相对变化 ≤ -min_improvement）且无 trade_rule 豁免
        # → ROLLBACK，先于证伪 REJECT 判定（证伪 + 恶化也应回滚，不再被 REJECT 短路）。
        if prim_chg < -primary.min_improvement:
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
