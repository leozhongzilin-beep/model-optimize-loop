"""M3 approval_gate 测试 (PRD §6 M3)。"""

from orchestration.approval_gate import ApprovalGate
from orchestration.schema import ExperimentPlan


def plan(**overrides) -> ExperimentPlan:
    base = {
        "experiment_id": "EXP-0042",
        "goal_id": "GOAL-ILT-001",
        "type": "LOSS_CHANGE",
        "risk_level": "L2",
        "changes": {"loss.weight": 0.1},
        "changed_files": ["losses/corner_loss.py"],
        "hypothesis": "corner-aware loss 降低 EPE",
    }
    base.update(overrides)
    return ExperimentPlan.model_validate(base)


def test_l0_l1_approved(tmp_framework):
    gate = ApprovalGate(tmp_framework)
    assert gate.check(plan(type="BASELINE_REPRODUCTION", risk_level="L0")) == "approved"
    assert gate.check(plan(type="HYPERPARAMETER_SEARCH", risk_level="L1")) == "approved"


def test_l2_approved_by_policy(tmp_framework):
    gate = ApprovalGate(tmp_framework)
    assert gate.check(plan(type="LOSS_CHANGE", risk_level="L2")) == "approved"


def test_l3_approved_in_risk_based(tmp_framework):
    gate = ApprovalGate(tmp_framework)
    assert gate.check(plan(type="ARCHITECTURE_CHANGE", risk_level="L3")) == "approved"


def test_l3_waiting_in_manual_mode(tmp_framework):
    gate = ApprovalGate(tmp_framework)
    assert gate.check(plan(type="ARCHITECTURE_CHANGE", risk_level="L3"), approval_mode="manual") == "waiting_human"


def test_l4_mandatory_review(tmp_framework):
    gate = ApprovalGate(tmp_framework)
    assert gate.check(plan(type="ARCHITECTURE_CHANGE", risk_level="L4")) == "waiting_human"


def test_l5_hard_deny(tmp_framework):
    gate = ApprovalGate(tmp_framework)
    assert gate.check(plan(type="ARCHITECTURE_CHANGE", risk_level="L5")) == "rejected"


def test_risk_escalation_from_experiment_type(tmp_framework):
    # 计划声称 L1 但类型为 ARCHITECTURE_CHANGE（推荐 L3）→ 升级处理
    gate = ApprovalGate(tmp_framework)
    p = plan(type="ARCHITECTURE_CHANGE", risk_level="L1")
    # risk_based: 升级到 L3 → recommended → approved; manual → waiting
    assert gate.check(p, approval_mode="risk_based") == "approved"
    assert gate.check(p, approval_mode="manual") == "waiting_human"
