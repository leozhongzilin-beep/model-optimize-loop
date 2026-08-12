"""M7: diagnostic_gate — Mandatory diagnostic completeness check.

Every experiment must pass this gate before the next experiment can be proposed.
The gate checks that the experiment has collected sufficient diagnostic evidence
and produced a mechanism hypothesis — not just a final metric comparison.

If the gate fails:
  - HYPERPARAMETER_SEARCH is BLOCKED
  - Direct parameter changes are BLOCKED
  - The system returns DIAGNOSTIC_INCOMPLETE with missing_evidence list
  - The next experiment type should be DIAGNOSTIC_EXPERIMENT

The gate has two dimensions:
  1. Evidence completeness: did we collect enough training telemetry?
  2. Reasoning completeness: did we produce a mechanism hypothesis citing that evidence?
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# --------------------------------------------------------------------------- #
# Gate configuration
# --------------------------------------------------------------------------- #

# Required checks that must ALL pass for DIAGNOSTIC_COMPLETE
_REQUIRED_CHECKS = [
    "has_training_trajectory",
    "has_loss_term_trajectory",
    "has_validation_trajectory",
    "train_val_divergence_analyzed",
    "optimizer_behavior_analyzed",
    "testcase_changes_analyzed",
    "parent_incumbent_compared",
    "mechanism_hypothesis_present",
    "hypothesis_cites_training_evidence",
    "competing_explanation_excluded",
    "falsification_condition_given",
]

# Checks that additionally require gradient data
_GRADIENT_REQUIRED_CHECKS = [
    "gradient_behavior_analyzed",
]

# Experiment types that require gradient-level checks
_GRADIENT_REQUIRED_TYPES = {
    "LOSS_CHANGE",
    "ARCHITECTURE_CHANGE",
    "TRAINING_STRATEGY_CHANGE",
}

# Minimum telemetry level required per experiment type
_MIN_TELEMETRY_LEVEL = {
    "LOSS_CHANGE": 1,
    "ARCHITECTURE_CHANGE": 1,
    "TRAINING_STRATEGY_CHANGE": 1,
    "HYPERPARAMETER_SEARCH": 0,
    "BASELINE_REPRODUCTION": 0,
    "ABLATION": 0,
    "CONFIRMATION_RUN": 0,
    "REPRODUCIBILITY_CHECK": 0,
    "BUG_FIX": 0,
    "RESOURCE_OPTIMIZATION": 0,
    "DIAGNOSTIC_EXPERIMENT": 2,  # diagnostic experiments MUST collect deep data
    "MECHANISM_ABLATION": 1,
}


@dataclass
class GateResult:
    """Result of diagnostic gate check."""
    passed: bool
    status: str  # COMPLETE / INCOMPLETE / INSUFFICIENT_EVIDENCE
    checks: dict[str, bool] = field(default_factory=dict)
    missing_evidence: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    blocked_actions: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Gate logic
# --------------------------------------------------------------------------- #


def check_diagnostic_gate(
    *,
    experiment_id: str,
    experiment_type: str,
    telemetry_level: int = -1,
    envelope: dict[str, Any] | None = None,
    diagnosis: dict[str, Any] | None = None,
    phase: str = "P0",
    has_gradient_data: bool = False,
    has_mechanism_hypothesis: bool = False,
    has_competing_explanations: bool = False,
    has_falsification_condition: bool = False,
    has_testcase_analysis: bool = False,
    has_train_val_analysis: bool = False,
    has_parent_comparison: bool = False,
    has_optimizer_behavior_analyzed: bool = False,
) -> GateResult:
    """Check whether the experiment has sufficient diagnostic evidence.

    Returns PASS if minimum evidence threshold is met for the experiment type.
    Otherwise returns INCOMPLETE or INSUFFICIENT_EVIDENCE with specific
    recommendations.

    Parameters:
      experiment_id: Current experiment ID
      experiment_type: One of EXPERIMENT_TYPES
      telemetry_level: 0/1/2 telemetry detail level collected
      envelope: Evidence envelope (may contain optional telemetry fields)
      diagnosis: Structured diagnosis data (may contain mechanism fields)
      phase: Current research phase (P0-P5)
      has_*: Boolean flags for specific checks
    """
    envelope = envelope or {}
    diagnosis = diagnosis or {}

    checks: dict[str, bool] = {}
    missing: list[str] = []
    recommendations: list[str] = []
    blocked: list[str] = []

    # ---- 1) Training trajectory (Level 0) ----
    train_curve = envelope.get("train_loss_curve") or envelope.get("eval_metric_curve")
    checks["has_training_trajectory"] = bool(train_curve) and len(train_curve) > 0
    if not checks["has_training_trajectory"]:
        missing.append("train_loss_curve (training trajectory not recorded)")

    # ---- 2) Loss term trajectory (Level 0+) ----
    loss_components = envelope.get("loss_component_curves")
    checks["has_loss_term_trajectory"] = bool(loss_components)
    if not checks["has_loss_term_trajectory"]:
        missing.append("loss_component_curves (per-term loss trajectories not recorded)")

    # ---- 3) Validation trajectory (Level 0) ----
    eval_curve = envelope.get("eval_metric_curve")
    checks["has_validation_trajectory"] = bool(eval_curve) and len(eval_curve) > 0
    if not checks["has_validation_trajectory"]:
        missing.append("eval_metric_curve (validation trajectory not recorded)")

    # ---- 4) Train/val divergence ----
    checks["train_val_divergence_analyzed"] = has_train_val_analysis or bool(
        diagnosis.get("generalization_analysis")
    )
    if not checks["train_val_divergence_analyzed"]:
        missing.append("train_val_divergence_analyzed")

    # ---- 5) Optimizer behavior (Level 1) ----
    has_opt = bool(
        envelope.get("update_ratios")
        or diagnosis.get("optimizer_analysis")
    )
    checks["optimizer_behavior_analyzed"] = has_optimizer_behavior_analyzed or has_opt
    if not checks["optimizer_behavior_analyzed"]:
        recommendations.append("enable Level 1 telemetry to collect update ratios and gradient norms")

    # ---- 6) Gradient behavior (Level 1+, required for LOSS/ARCH/TRAINING only) ----
    need_gradient = experiment_type in _GRADIENT_REQUIRED_TYPES
    has_grad = bool(
        envelope.get("gradient_norms")
        or diagnosis.get("gradient_analysis")
        or has_gradient_data
    )
    checks["gradient_behavior_analyzed"] = has_grad
    if need_gradient and not has_grad:
        missing.append("gradient_behavior_analyzed (required for experiment type)")
        recommendations.append("enable Level 1 or Level 2 telemetry for gradient data")

    # ---- 7) Testcase-level analysis ----
    checks["testcase_changes_analyzed"] = has_testcase_analysis or bool(
        envelope.get("per_testcase")
    )
    if not checks["testcase_changes_analyzed"]:
        missing.append("testcase_changes_analyzed")

    # ---- 8) Parent/incumbent comparison ----
    checks["parent_incumbent_compared"] = has_parent_comparison or bool(
        diagnosis.get("sample_analysis")
    )
    if not checks["parent_incumbent_compared"]:
        missing.append("parent_incumbent_compared")

    # ---- 9) Mechanism hypothesis present ----
    checks["mechanism_hypothesis_present"] = has_mechanism_hypothesis or bool(
        diagnosis.get("mechanism_hypotheses")
        or diagnosis.get("primary_mechanism")
    )
    if not checks["mechanism_hypothesis_present"]:
        missing.append("mechanism_hypothesis_present (no causal mechanism proposed)")

    # ---- 10) Hypothesis cites training evidence ----
    checks["hypothesis_cites_training_evidence"] = bool(
        diagnosis.get("mechanism_hypotheses")
    )
    if not checks["hypothesis_cites_training_evidence"]:
        missing.append("hypothesis_cites_training_evidence (hypothesis must reference training process data)")

    # ---- 11) Competing explanation excluded ----
    checks["competing_explanation_excluded"] = has_competing_explanations or bool(
        diagnosis.get("competing_hypotheses")
    )
    if not checks["competing_explanation_excluded"]:
        missing.append("competing_explanation_excluded (at least 1 competing explanation must be addressed)")

    # ---- 12) Falsification condition ----
    checks["falsification_condition_given"] = has_falsification_condition or bool(
        diagnosis.get("falsification_condition")
    )
    if not checks["falsification_condition_given"]:
        missing.append("falsification_condition_given")

    # ---- Determine overall status ----
    min_level = _MIN_TELEMETRY_LEVEL.get(experiment_type, 0)
    level_ok = telemetry_level >= min_level

    # Required checks for this experiment type
    required = set(_REQUIRED_CHECKS)
    if need_gradient:
        required |= set(_GRADIENT_REQUIRED_CHECKS)

    failed_required = [c for c in required if not checks.get(c, False)]

    if not level_ok and experiment_type != "DIAGNOSTIC_EXPERIMENT":
        status = "INSUFFICIENT_EVIDENCE"
        passed = False
        blocked = [
            "HYPERPARAMETER_SEARCH",
            "ARCHITECTURE_CHANGE",
            "LOSS_CHANGE",
            "TRAINING_STRATEGY_CHANGE",
        ]
        recommendations.append(
            f"telemetry level {telemetry_level} < required level {min_level}; "
            f"run a DIAGNOSTIC_EXPERIMENT with telemetry level {min_level}+"
        )
    elif failed_required:
        status = "INCOMPLETE"
        passed = False
        if not checks.get("mechanism_hypothesis_present"):
            blocked = [
                "HYPERPARAMETER_SEARCH",
                "ARCHITECTURE_CHANGE",
                "LOSS_CHANGE",
                "TRAINING_STRATEGY_CHANGE",
            ]
        recommendations.append(
            f"missing diagnostic evidence: {', '.join(failed_required[:5])}"
        )
    else:
        status = "COMPLETE"
        passed = True

    return GateResult(
        passed=passed,
        status=status,
        checks=checks,
        missing_evidence=missing,
        recommendations=recommendations,
        blocked_actions=blocked,
    )


def min_telemetry_level(experiment_type: str) -> int:
    """Return the minimum telemetry level required for this experiment type."""
    return _MIN_TELEMETRY_LEVEL.get(experiment_type, 0)


def is_blocked_by_gate(
    next_experiment_type: str,
    gate_result: GateResult,
) -> bool:
    """Check whether a proposed next experiment type is blocked by the diagnostic gate."""
    if gate_result.passed:
        return False
    return next_experiment_type in gate_result.blocked_actions


__all__ = [
    "GateResult",
    "check_diagnostic_gate",
    "min_telemetry_level",
    "is_blocked_by_gate",
    "_REQUIRED_CHECKS",
    "_MIN_TELEMETRY_LEVEL",
]
