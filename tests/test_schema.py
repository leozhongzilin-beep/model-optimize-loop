"""M1 schema 测试 (PRD §6 M1)。"""

import pytest
from pydantic import ValidationError

from orchestration.schema import (
    Candidate,
    Diagnosis,
    FalsificationRule,
    ResearchGoal,
    SecondaryMetricDef,
    dump,
    validate,
)


def _goal() -> ResearchGoal:
    return ResearchGoal(
        goal_id="GOAL-ILT-001",
        title="降低 EPE",
        domain="ai_ilt",
        primary_metric={"name": "EPE", "direction": "minimize", "target": 5.0, "min_improvement": 0.02},
        secondary_metrics=[
            SecondaryMetricDef(name="L2", direction="minimize", max_standalone_regress=0.10),
            SecondaryMetricDef(name="PVB", direction="minimize", max_standalone_regress=0.05),
        ],
        trade_rules=[
            {
                "id": "primary_gain_offsets_secondary",
                "trigger": {"metric": "EPE", "improve_at_least": 0.05},
                "allow": {"regress": {"L2": 0.10, "PVB": 0.10}},
            }
        ],
        hard_constraints=[{"name": "runtime_ms", "max": 30000}],
        primary_floor={"EPE": 8.0},
    )


def _candidate(**overrides) -> dict:
    base = {
        "experiment_id": "EXP-0042",
        "parent_run_id": "EXP-0038",
        "goal_id": "GOAL-ILT-001",
        "type": "LOSS_CHANGE",
        "risk_level": "L2",
        "hypothesis_block": {
            "observation": "EPE 在 epoch 80 后停滞",
            "diagnosis": "损失对角点惩罚不足",
            "hypothesis": "corner-aware loss 可降低 corner EPE",
            "change": "corner_loss.py + weight 0.1",
            "expected_outcome": {"EPE": "-0.3 or better", "PVB": "regression < 2%"},
            "falsification_condition": "EPE 改善 < 0.1 或 PVB 退化 > 5%",
            "falsification_rules": [
                {"metric": "EPE", "condition": "relative_improve_lt", "value": 0.1},
                {"metric": "PVB", "condition": "relative_regress_gt", "value": 0.05},
            ],
        },
        "variables_changed": {"primary": 1},
        "changes": {"loss.weight": 0.1},
        "description": "corner-aware loss 实验",
    }
    base.update(overrides)
    return base


class TestResearchGoal:
    def test_valid_goal(self):
        g = _goal()
        assert g.primary_metric.name == "EPE"
        assert len(g.secondary_metrics) == 2

    def test_primary_metric_duplicated_in_secondary_rejected(self):
        data = _goal().model_dump()
        data["secondary_metrics"] = [{"name": "EPE", "direction": "minimize", "max_standalone_regress": 0.1}]
        with pytest.raises(ValidationError):
            ResearchGoal.model_validate(data)

    def test_duplicate_secondary_names_rejected(self):
        data = _goal().model_dump()
        data["secondary_metrics"] = [
            {"name": "L2", "direction": "minimize", "max_standalone_regress": 0.1},
            {"name": "L2", "direction": "minimize", "max_standalone_regress": 0.1},
        ]
        with pytest.raises(ValidationError):
            ResearchGoal.model_validate(data)

    def test_validate_and_dump_roundtrip(self):
        obj = validate(_goal().model_dump(), ResearchGoal)
        d = dump(obj)
        assert d["goal_id"] == "GOAL-ILT-001"


class TestCandidateHypothesisRule:
    def test_reasoning_type_requires_hypothesis(self):
        with pytest.raises(ValidationError):
            Candidate.model_validate(_candidate(hypothesis_block=None))

    def test_hyperparameter_search_may_omit_hypothesis(self):
        c = Candidate.model_validate(
            _candidate(type="HYPERPARAMETER_SEARCH", hypothesis_block=None, risk_level="L1")
        )
        assert c.hypothesis_block is None

    def test_architecture_change_requires_hypothesis(self):
        with pytest.raises(ValidationError):
            Candidate.model_validate(_candidate(type="ARCHITECTURE_CHANGE", hypothesis_block=None))

    def test_multivariate_requires_exploratory(self):
        with pytest.raises(ValidationError):
            Candidate.model_validate(_candidate(variables_changed={"primary": 1, "total": 2, "exploratory": False}))

    def test_multivariate_exploratory_ok(self):
        c = Candidate.model_validate(
            _candidate(variables_changed={"primary": 1, "total": 2, "exploratory": True})
        )
        assert c.variables_changed.exploratory

    def test_primary_must_be_one(self):
        with pytest.raises(ValidationError):
            Candidate.model_validate(_candidate(variables_changed={"primary": 2}))

    def test_bad_risk_level_rejected(self):
        with pytest.raises(ValidationError):
            Candidate.model_validate(_candidate(risk_level="L9"))

    def test_falsification_rule_requires_value(self):
        with pytest.raises(ValidationError):
            FalsificationRule.model_validate({"metric": "EPE", "condition": "absolute_exceed", "value": None})

    def test_hypothesis_block_optional_for_ablation(self):
        # ABLATION 按 PRD 属于推理型吗? 不 —— ABLATION 是单独类型, 不强制假设块
        c = Candidate.model_validate(_candidate(type="ABLATION", hypothesis_block=None, risk_level="L2"))
        assert c.hypothesis_block is None


class TestDiagnosis:
    def test_diagnosis_accepts_failure_mode(self):
        d = Diagnosis.model_validate({
            "experiment_id": "EXP-0060",
            "summary": "过拟合",
            "failure_mode": "OVERFITTING",
        })
        assert d.failure_mode == "OVERFITTING"

    def test_invalid_failure_mode_rejected(self):
        with pytest.raises(ValidationError):
            Diagnosis.model_validate({
                "experiment_id": "EXP-0060",
                "summary": "bad",
                "failure_mode": "NOT_A_MODE",
            })

    def test_failure_mode_defaults_to_unknown(self):
        d = Diagnosis.model_validate({"experiment_id": "EXP-0060", "summary": "s"})
        assert d.failure_mode == "UNKNOWN"

    def test_finding_defaults(self):
        d = Diagnosis.model_validate({
            "experiment_id": "EXP-0060", "summary": "s",
            "findings": [{"claim": "train 下降", "evidence": ["train_still_declining=True"], "confidence": 0.8}],
        })
        assert d.findings[0].type == "NEUTRAL"
        assert d.findings[0].confidence == 0.8
