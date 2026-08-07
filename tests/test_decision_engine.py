"""M5 decision_engine 测试 (PRD §6 M5 — 核心)。"""

from orchestration.decision_engine import (
    evaluate,
    evaluate_falsification,
    evaluate_stop,
)
from orchestration.schema import FalsificationRule, ResearchGoal, SecondaryMetricDef


def goal(**overrides) -> ResearchGoal:
    base = {
        "goal_id": "GOAL-ILT-001",
        "title": "降低 EPE",
        "domain": "ai_ilt",
        "primary_metric": {"name": "EPE", "direction": "minimize", "target": 5.0, "min_improvement": 0.02},
        "secondary_metrics": [
            SecondaryMetricDef(name="L2", direction="minimize", max_standalone_regress=0.10),
            SecondaryMetricDef(name="PVB", direction="minimize", max_standalone_regress=0.05),
        ],
        "trade_rules": [
            {
                "id": "primary_gain_offsets_secondary",
                "trigger": {"metric": "EPE", "improve_at_least": 0.05},
                "allow": {"regress": {"L2": 0.10, "PVB": 0.10}},
            },
            {
                "id": "secondary_gain_offsets_primary",
                "trigger": {"metric": ["L2", "PVB"], "improve_at_least": 0.10},
                "allow": {"regress": {"EPE": 0.01}},
            },
        ],
        "hard_constraints": [{"name": "runtime_ms", "max": 30000}, {"name": "peak_memory_gb", "max": 22}],
        "primary_floor": {"EPE": 8.0},
        "constraints": {"max_iterations": 20, "max_gpu_hours": 120, "max_single_run_hours": 12},
        "stop_policy": {"no_improvement_rounds": 3},
    }
    base.update(overrides)
    return ResearchGoal.model_validate(base)


BASELINE = {"EPE": 5.6, "L2": 10000.0, "PVB": 200.0}


def call(result, baseline=BASELINE, g=None, **kw):
    g = g or goal()
    return evaluate(result=result, baseline=baseline, goal=g, experiment_id="EXP-0042", **kw)


class TestRunFailureRollback:
    def test_crashed_run_rollbacks(self):
        # 运行崩溃无有效指标 → ROLLBACK (Spec §10.4)
        d = call({}, run_status="CRASHED")
        assert d.decision == "ROLLBACK"
        assert "run_failed" in d.reason

    def test_oom_run_rollbacks(self):
        d = call({}, run_status="OOM")
        assert d.decision == "ROLLBACK"

    def test_invalid_run_rollbacks(self):
        d = call({}, run_status="INVALID")
        assert d.decision == "ROLLBACK"

    def test_completed_run_not_rollback(self):
        d = call({"EPE": 5.3, "L2": 9900.0, "PVB": 200.0}, run_status="COMPLETED")
        assert d.decision == "KEEP_AS_BEST"


class TestExperimentId:
    def test_experiment_id_flows_through_decision(self):
        # A1: Decision.experiment_id 必须来自调用方，而非硬编码 "unknown"
        d = call({"EPE": 5.3, "L2": 9900.0, "PVB": 200.0})
        assert d.experiment_id == "EXP-0042"

    def test_experiment_id_required(self):
        import pytest

        g = goal()
        with pytest.raises(TypeError):
            evaluate(result={"EPE": 5.3, "L2": 9900.0, "PVB": 200.0}, baseline=BASELINE, goal=g)


class TestAcceptance:
    def test_primary_improved_secondary_ok_keeps_best(self):
        d = call({"EPE": 5.3, "L2": 9900.0, "PVB": 200.0, "runtime_ms": 1000.0})
        assert d.decision == "KEEP_AS_BEST"

    def test_primary_no_improvement_rejects(self):
        d = call({"EPE": 5.6, "L2": 9900.0, "PVB": 200.0, "runtime_ms": 1000.0})
        assert d.decision == "REJECT"

    def test_primary_regression_rollbacks(self):
        # EPE 5.6->6.0 = -7.1% (≤ -min 2%) 且无 trade_rule → ROLLBACK（撤销改动）
        d = call({"EPE": 6.0, "L2": 9900.0, "PVB": 200.0, "runtime_ms": 1000.0})
        assert d.decision == "ROLLBACK"
        assert "regressed" in d.reason

    def test_small_regression_within_threshold_rejects(self):
        # EPE 5.6->5.65 = -0.9%（在 -min 2% 内）→ REJECT（无收益但无害，保留改动）
        d = call({"EPE": 5.65, "L2": 10000.0, "PVB": 200.0, "runtime_ms": 1000.0})
        assert d.decision == "REJECT"

    def test_secondary_standalone_regression_rejects_when_primary_not_enough(self):
        # EPE 改善 3% (>= min 2%) 但 PVB 退化 8% (> standalone 5%) 且无 trade_rule 覆盖 → REJECT
        d = call({"EPE": 5.43, "L2": 9900.0, "PVB": 216.0, "runtime_ms": 1000.0})
        assert d.decision == "REJECT"


class TestTradeRules:
    def test_primary_gain_offsets_secondary(self):
        # EPE 改善 6% (>=5%), PVB 退化 8% (>standalone 5% 但 <=trade allow 10%)
        d = call({"EPE": 5.26, "L2": 10000.0, "PVB": 216.0, "runtime_ms": 1000.0})
        assert d.decision == "KEEP_AS_BEST"
        assert "trade_rule" in d.reason

    def test_secondary_gain_offsets_primary(self):
        # L2 改善 12% (>=10%), EPE 退化 0.5% (<= 1%)
        d = call({"EPE": 5.63, "L2": 8800.0, "PVB": 200.0, "runtime_ms": 1000.0})
        assert d.decision == "KEEP_AS_CANDIDATE"
        assert "secondary_gain_offsets_primary" in d.reason

    def test_trade_rule_allowance_must_cover_all_regressed(self):
        # EPE 改善 6% 触发 rule1, 但 L2 退化 12% (> rule1 allow 10%) → 不覆盖 → REJECT
        d = call({"EPE": 5.26, "L2": 11200.0, "PVB": 200.0, "runtime_ms": 1000.0})
        assert d.decision == "REJECT"

    def test_covering_rule_wins_over_first_triggered(self):
        # 回归: 旧实现只取第一条被触发的规则, 若其 allowance 覆盖不了全部劣化指标,
        # 后续更宽的规则被遮蔽 → 误拒。规则 B(触发+宽允许) 应胜过规则 A(触发+窄允许)。
        g = goal(trade_rules=[
            {
                "id": "A",
                "trigger": {"metric": "EPE", "improve_at_least": 0.05},
                "allow": {"regress": {"L2": 0.10, "PVB": 0.10}},
            },
            {
                "id": "B",
                "trigger": {"metric": "PVB", "improve_at_least": 0.08},
                "allow": {"regress": {"L2": 0.30}},
            },
        ])
        # EPE +6% (触发 A), PVB +8% (触发 B), L2 -12% (>A 允许 10%, 但 <=B 允许 30%)
        d = call({"EPE": 5.26, "L2": 11200.0, "PVB": 184.0, "runtime_ms": 1000.0}, g=g)
        assert d.decision == "KEEP_AS_BEST"
        assert "trade_rule" in d.reason

    def test_primary_floor_no_exemption_rollbacks(self):
        # 主指标退化 60% 越过 floor 8.0，即使 L2 大幅改善触发 rule2 也不豁免 → ROLLBACK
        d = call({"EPE": 9.0, "L2": 8000.0, "PVB": 200.0, "runtime_ms": 1000.0})
        assert d.decision == "ROLLBACK"
        assert "primary_floor" in d.reason


class TestHardConstraints:
    def test_runtime_exceeded_rejects(self):
        d = call({"EPE": 5.3, "L2": 9900.0, "PVB": 200.0, "runtime_ms": 40000.0})
        assert d.decision == "REJECT"
        assert "hard_constraints" in d.reason

    def test_memory_exceeded_rejects(self):
        d = call({"EPE": 5.3, "L2": 9900.0, "PVB": 200.0, "peak_memory_gb": 25.0})
        assert d.decision == "REJECT"


class TestBestComparison:
    def test_not_beating_best_is_candidate(self):
        best = {"EPE": 5.1, "L2": 9500.0, "PVB": 190.0}
        d = call({"EPE": 5.3, "L2": 9900.0, "PVB": 200.0}, best=best)
        assert d.decision == "KEEP_AS_CANDIDATE"

    def test_beating_best_keeps_best(self):
        best = {"EPE": 5.1, "L2": 9500.0, "PVB": 190.0}
        d = call({"EPE": 5.0, "L2": 9900.0, "PVB": 200.0}, best=best)
        assert d.decision == "KEEP_AS_BEST"


class TestConfirmationAndReview:
    def test_single_seed_structural_change_requires_confirmation(self):
        d = call(
            {"EPE": 5.3, "L2": 9900.0, "PVB": 200.0},
            single_seed=True,
            experiment_type="LOSS_CHANGE",
        )
        assert d.decision == "RUN_CONFIRMATION"
        assert d.next_experiment["type"] == "CONFIRMATION_RUN"

    def test_multi_seed_loss_change_keeps_best(self):
        d = call(
            {"EPE": 5.3, "L2": 9900.0, "PVB": 200.0},
            single_seed=False,
            experiment_type="LOSS_CHANGE",
        )
        assert d.decision == "KEEP_AS_BEST"

    def test_l3_promotion_requires_human_review(self):
        d = call(
            {"EPE": 5.3, "L2": 9900.0, "PVB": 200.0},
            experiment_type="ARCHITECTURE_CHANGE",
            risk_level="L3",
        )
        assert d.decision == "REQUEST_HUMAN_REVIEW"
        assert d.next_experiment["promotion"] is True


class TestFalsification:
    RULES = [
        FalsificationRule.model_validate({"metric": "EPE", "condition": "relative_improve_lt", "value": 0.1}),
        FalsificationRule.model_validate({"metric": "PVB", "condition": "relative_regress_gt", "value": 0.05}),
    ]

    def test_falsified_when_improvement_below_rule(self):
        # EPE 改善仅 0.9% (< 10%) → FALSIFIED
        outcome = evaluate_falsification(self.RULES, {"EPE": 5.55, "PVB": 200.0}, BASELINE)
        assert outcome == "FALSIFIED"

    def test_confirmed_when_rules_met(self):
        outcome = evaluate_falsification(self.RULES, {"EPE": 5.0, "PVB": 200.0}, BASELINE)
        assert outcome == "CONFIRMED"

    def test_falsified_leads_reject_when_policy_fails(self):
        d = call(
            {"EPE": 5.55, "L2": 10000.0, "PVB": 200.0},
            hypothesis_rules=self.RULES,
        )
        assert d.hypothesis_outcome == "FALSIFIED"
        assert d.decision == "REJECT"

    def test_falsified_with_clear_primary_regression_rolls_back(self):
        # M4 决策修正：证伪 + 主指标明显恶化（EPE 5.6->5.8 = -3.6% ≤ -min 2%）
        # → ROLLBACK（撤销改动），不再被证伪 REJECT 短路。
        d = call(
            {"EPE": 5.8, "L2": 9900.0, "PVB": 200.0},
            hypothesis_rules=self.RULES,
        )
        assert d.hypothesis_outcome == "FALSIFIED"
        assert d.decision == "ROLLBACK"
        assert "regressed" in d.reason

    def test_falsified_with_flat_primary_rejects(self):
        # 证伪但主指标持平（0% 变化，未明显恶化）→ REJECT（无收益但无害，不撤销）
        d = call(
            {"EPE": 5.6, "L2": 9900.0, "PVB": 200.0},
            hypothesis_rules=self.RULES,
        )
        assert d.hypothesis_outcome == "FALSIFIED"
        assert d.decision == "REJECT"

    def test_falsified_but_metrics_improved_requests_human(self):
        # EPE 改善 6%, PVB 退化 8%: policy 接受(trade_rule1) 但假设被证伪 → 人工
        d = call(
            {"EPE": 5.26, "L2": 10000.0, "PVB": 216.0},
            hypothesis_rules=[
                FalsificationRule.model_validate(
                    {"metric": "PVB", "condition": "relative_regress_gt", "value": 0.05}
                ),
            ],
        )
        assert d.hypothesis_outcome == "FALSIFIED"
        assert d.decision == "REQUEST_HUMAN_REVIEW"


class TestStopConditions:
    def test_target_reached(self):
        g = goal(primary_metric={"name": "EPE", "direction": "minimize", "target": 5.0})
        s = evaluate_stop(goal=g, result={"EPE": 4.9})
        assert s == "STOP_TARGET_REACHED"

    def test_iterations_exhausted(self):
        g = goal(constraints={"max_iterations": 20, "max_gpu_hours": 120, "max_single_run_hours": 12})
        s = evaluate_stop(goal=g, iterations_used=20)
        assert s == "STOP_BUDGET_EXHAUSTED"

    def test_gpu_hours_exhausted(self):
        g = goal(constraints={"max_iterations": 20, "max_gpu_hours": 120, "max_single_run_hours": 12})
        s = evaluate_stop(goal=g, gpu_hours_used=120.0)
        assert s == "STOP_BUDGET_EXHAUSTED"

    def test_no_improvement_rounds(self):
        g = goal(stop_policy={"no_improvement_rounds": 3})
        s = evaluate_stop(goal=g, no_improvement_rounds=3)
        assert s == "STOP_BUDGET_EXHAUSTED"

    def test_continue_when_no_stop(self):
        g = goal()
        s = evaluate_stop(goal=g, result={"EPE": 5.5}, iterations_used=1, gpu_hours_used=2, no_improvement_rounds=0)
        assert s is None
