"""M1: Pydantic schemas — 全部其他模块的依赖底座 (PRD §4.3 M1 / §4.4).

提供 PRD 要求的最小接口: ``validate(obj) -> obj``, ``dump(obj) -> dict``。
校验规则 (PRD §4.4 定案):
- Candidate.type ∈ {LOSS_CHANGE, ARCHITECTURE_CHANGE, TRAINING_STRATEGY_CHANGE} 时 hypothesis_block 必填;
  HYPERPARAMETER_SEARCH 时可降级为单句 hypothesis。
- Candidate.variables_changed.primary 必须 == 1; 多变量 (total > 1) 必须 exploratory: true。
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

# --------------------------------------------------------------------------- #
# 枚举 / 常量
# --------------------------------------------------------------------------- #

EXPERIMENT_TYPES = [
    "BASELINE_REPRODUCTION",
    "HYPERPARAMETER_SEARCH",
    "ARCHITECTURE_CHANGE",
    "LOSS_CHANGE",
    "TRAINING_STRATEGY_CHANGE",
    "BUG_FIX",
    "RESOURCE_OPTIMIZATION",
    "ABLATION",
    "REPRODUCIBILITY_CHECK",
    "CONFIRMATION_RUN",
    "DIAGNOSTIC_EXPERIMENT",
    "MECHANISM_ABLATION",
]

RISK_LEVELS = ["L0", "L1", "L2", "L3", "L4", "L5"]

# 推理型实验: 必须携带完整假设块 (PRD §4.4 强制规则)
REASONING_TYPES = {"LOSS_CHANGE", "ARCHITECTURE_CHANGE", "TRAINING_STRATEGY_CHANGE"}

DECISION_TYPES = [
    "KEEP_AS_BEST",
    "KEEP_AS_CANDIDATE",
    "REJECT",
    "ROLLBACK",
    "RUN_CONFIRMATION",
    "RUN_ABLATION",
    "CONTINUE_SEARCH",
    "REVISE_HYPOTHESIS",
    "REVISE_DIAGNOSIS",
    "STOP_TARGET_REACHED",
    "STOP_BUDGET_EXHAUSTED",
    "REQUEST_HUMAN_REVIEW",
]

HYPOTHESIS_OUTCOMES = ["CONFIRMED", "FALSIFIED", "UNDETERMINED"]

ExperimentType = Literal[
    "BASELINE_REPRODUCTION",
    "HYPERPARAMETER_SEARCH",
    "ARCHITECTURE_CHANGE",
    "LOSS_CHANGE",
    "TRAINING_STRATEGY_CHANGE",
    "BUG_FIX",
    "RESOURCE_OPTIMIZATION",
    "ABLATION",
    "REPRODUCIBILITY_CHECK",
    "CONFIRMATION_RUN",
    "DIAGNOSTIC_EXPERIMENT",
    "MECHANISM_ABLATION",
]

RiskLevel = Literal["L0", "L1", "L2", "L3", "L4", "L5"]

DecisionType = Literal[
    "KEEP_AS_BEST",
    "KEEP_AS_CANDIDATE",
    "REJECT",
    "ROLLBACK",
    "RUN_CONFIRMATION",
    "RUN_ABLATION",
    "CONTINUE_SEARCH",
    "REVISE_HYPOTHESIS",
    "REVISE_DIAGNOSIS",
    "STOP_TARGET_REACHED",
    "STOP_BUDGET_EXHAUSTED",
    "REQUEST_HUMAN_REVIEW",
]

HypothesisOutcome = Literal["CONFIRMED", "FALSIFIED", "UNDETERMINED"]


def utcnow_iso() -> str:
    """时区无关的 ISO 时间戳（决策/状态落库用）。"""
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def validate(obj: dict, model_cls: type[BaseModel]) -> BaseModel:
    """PRD 接口: 校验并返回模型实例。非法输入抛 ValidationError。"""
    return model_cls.model_validate(obj)


def dump(obj: BaseModel) -> dict[str, Any]:
    """PRD 接口: 模型转 dict（JSON 可序列化）。"""
    return obj.model_dump(mode="json")


# --------------------------------------------------------------------------- #
# ResearchGoal (Spec §7.1 + PRD §4.4)
# --------------------------------------------------------------------------- #


class MetricDef(BaseModel):
    name: str
    direction: Literal["minimize", "maximize"] = "minimize"
    target: float | None = None
    min_improvement: float = Field(default=0.02, ge=0.0)


class SecondaryMetricDef(MetricDef):
    # 主指标改善时可容忍的次指标最大相对退化
    max_standalone_regress: float = Field(default=0.10, ge=0.0)


class HardConstraint(BaseModel):
    name: str
    max: float


class TradeRuleTrigger(BaseModel):
    metric: str | list[str]
    improve_at_least: float = Field(ge=0.0)


class TradeRuleAllow(BaseModel):
    # metric name -> 最大允许相对退化
    regress: dict[str, float]


class TradeRule(BaseModel):
    id: str
    trigger: TradeRuleTrigger
    allow: TradeRuleAllow


class GoalConstraints(BaseModel):
    max_iterations: int = Field(default=20, ge=1)
    max_gpu_hours: float = Field(default=120, ge=0)
    max_single_run_hours: float = Field(default=12, ge=0)


class GoalExecution(BaseModel):
    backend: Literal["local", "ssh"] = "local"
    ssh_host: str | None = None
    ssh_user: str | None = None
    remote_path: str | None = None


class StopPolicy(BaseModel):
    no_improvement_rounds: int = Field(default=3, ge=1)


class ResearchGoal(BaseModel):
    goal_id: str
    title: str
    domain: str = "ai_ilt"
    primary_metric: MetricDef
    secondary_metrics: list[SecondaryMetricDef] = Field(default_factory=list)
    trade_rules: list[TradeRule] = Field(default_factory=list)
    hard_constraints: list[HardConstraint] = Field(default_factory=list)
    primary_floor: dict[str, float] = Field(default_factory=dict)
    constraints: GoalConstraints = Field(default_factory=GoalConstraints)
    frozen_scope: str = "constitution/immutable_paths.yaml"
    approval_mode: Literal["risk_based", "manual"] = "risk_based"
    baseline: dict[str, Any] = Field(default_factory=dict)
    execution: GoalExecution = Field(default_factory=GoalExecution)
    stop_policy: StopPolicy = Field(default_factory=StopPolicy)
    status: Literal["ACTIVE", "PAUSED", "TERMINATED", "COMPLETED"] = "ACTIVE"
    created_at: str | None = None

    @model_validator(mode="after")
    def _check_consistency(self) -> "ResearchGoal":
        names = [m.name for m in self.secondary_metrics]
        if self.primary_metric.name in names:
            raise ValueError("primary metric 不得同时出现在 secondary_metrics")
        if len(names) != len(set(names)):
            raise ValueError("secondary_metrics 名称重复")
        return self


# --------------------------------------------------------------------------- #
# Candidate / Hypothesis (PRD §4.4, Q4 假设驱动核心)
# --------------------------------------------------------------------------- #


class FalsificationRule(BaseModel):
    """结构化证伪条件 —— decision_engine 用其确定性判定 hypothesis outcome。

    - relative_improve_lt: 相对改善 < value 即证伪 (minimize)
    - relative_regress_gt: 相对退化 > value 即证伪
    - absolute_exceed:     绝对指标值 > value 即证伪 (minimize)
    """

    metric: str
    condition: Literal["relative_improve_lt", "relative_regress_gt", "absolute_exceed"]
    value: float | None = None

    @model_validator(mode="after")
    def _value_required(self) -> "FalsificationRule":
        if self.value is None:
            raise ValueError("falsification rule 必须提供 value")
        return self


class HypothesisBlock(BaseModel):
    observation: str
    diagnosis: str
    hypothesis: str
    change: str
    expected_outcome: dict[str, str] = Field(default_factory=dict)
    # 人类可读证伪条件 (PRD schema)
    falsification_condition: str
    # 结构化证伪规则 (decision_engine 消费; 可缺省 → outcome 为 UNDETERMINED)
    falsification_rules: list[FalsificationRule] = Field(default_factory=list)


class VariablesChanged(BaseModel):
    primary: int = Field(default=1, ge=0)
    total: int | None = Field(default=None, ge=0)
    exploratory: bool = False

    @model_validator(mode="after")
    def _total_defaults(self) -> "VariablesChanged":
        if self.total is None:
            self.total = self.primary
        return self


class Candidate(BaseModel):
    experiment_id: str
    parent_run_id: str | None = None
    goal_id: str = "GOAL-ILT-001"
    type: ExperimentType
    risk_level: RiskLevel = "L1"
    hypothesis_block: HypothesisBlock | None = None
    variables_changed: VariablesChanged = Field(default_factory=VariablesChanged)
    changes: dict[str, Any] = Field(default_factory=dict)
    description: str = ""
    seeds: list[int] = Field(default_factory=list)
    created_at: str | None = None

    @model_validator(mode="after")
    def _check_hypothesis_and_variables(self) -> "Candidate":
        # 推理型实验假设块必填
        if self.type in REASONING_TYPES and self.hypothesis_block is None:
            raise ValueError(f"type={self.type} 必须携带 hypothesis_block")
        # 变量约束
        if self.variables_changed.primary != 1:
            raise ValueError("variables_changed.primary 必须为 1")
        total = self.variables_changed.total or 1
        if total > 1 and not self.variables_changed.exploratory:
            raise ValueError("多变量改动 (total>1) 必须标记 exploratory: true")
        return self


# --------------------------------------------------------------------------- #
# ExperimentPlan (Spec §9.3)
# --------------------------------------------------------------------------- #


class ExperimentPlan(BaseModel):
    experiment_id: str
    parent_run_id: str | None = None
    goal_id: str
    type: ExperimentType
    risk_level: RiskLevel = "L1"
    hypothesis: str | None = None
    changes: dict[str, Any] = Field(default_factory=dict)
    changed_files: list[str] = Field(default_factory=list)
    expected_metrics: dict[str, str] = Field(default_factory=dict)
    success_condition: str = ""
    failure_condition: str = ""
    rollback_strategy: str = "git checkout -- changed files + worktree delete"
    estimated_gpu_hours: float = 0.0
    approval_required: bool = False
    workspace: str | None = None
    created_at: str | None = None


# --------------------------------------------------------------------------- #
# ExperimentRecord / 指标 (Spec §19)
# --------------------------------------------------------------------------- #


class MetricValue(BaseModel):
    name: str
    value: float
    split: str = "test"
    aggregation: str = "mean"
    evaluator_hash: str | None = None


class ExperimentRecord(BaseModel):
    experiment_id: str
    parent_id: str | None = None
    goal_id: str
    type: str
    status: Literal[
        "RUNNING", "COMPLETED", "FAILED", "CRASHED", "TIMEOUT", "OOM", "INVALID",
        "ROLLED_BACK", "ROLLBACK_EXHAUSTED",
    ] = "RUNNING"
    hypothesis: str | None = None
    branch: str | None = None
    commit: str | None = None
    workspace: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, float] = Field(default_factory=dict)
    baseline_metrics: dict[str, float] = Field(default_factory=dict)
    seed: int | None = None
    single_seed: bool = False
    environment: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    constitution_version: str | None = None
    created_at: str | None = None
    completed_at: str | None = None


# --------------------------------------------------------------------------- #
# Diagnosis (Spec §14.2)
# --------------------------------------------------------------------------- #


class Finding(BaseModel):
    type: Literal["POSITIVE", "NEGATIVE", "NEUTRAL", "RISK"] = "NEUTRAL"
    claim: str
    evidence: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


# 归因失败模式（diagnosis_engine 输出；Q9/Q18 定案，单标签 dominant）
FAILURE_MODES = [
    "OVERFITTING",
    "PATTERN_REGRESSION",
    "SEED_NOISE",
    "INSUFFICIENT_EVIDENCE",
    "UNKNOWN",
]

FailureMode = Literal[
    "OVERFITTING",
    "PATTERN_REGRESSION",
    "SEED_NOISE",
    "INSUFFICIENT_EVIDENCE",
    "UNKNOWN",
]


class Diagnosis(BaseModel):
    experiment_id: str
    summary: str
    failure_mode: FailureMode = "UNKNOWN"
    findings: list[Finding] = Field(default_factory=list)
    risks: list[Finding] = Field(default_factory=list)
    next_hypotheses: list[str] = Field(default_factory=list)
    created_at: str | None = None


# --------------------------------------------------------------------------- #
# Mechanism Diagnosis System (M7 — Mechanism-driven Scientific Diagnosis)
# --------------------------------------------------------------------------- #

MECHANISM_HYPOTHESIS_STATUSES = [
    "HYPOTHESIS", "SUPPORTED", "CONFIRMED", "FALSIFIED", "INCONCLUSIVE",
]
MechanismHypothesisStatus = Literal[
    "HYPOTHESIS", "SUPPORTED", "CONFIRMED", "FALSIFIED", "INCONCLUSIVE",
]

DIAGNOSTIC_STATUSES = [
    "COMPLETE", "INCOMPLETE", "INSUFFICIENT_EVIDENCE",
]
DiagnosticStatus = Literal[
    "COMPLETE", "INCOMPLETE", "INSUFFICIENT_EVIDENCE",
]

MECHANISM_DECISION_TYPES = [
    "DIAGNOSTIC_COMPLETE",
    "DIAGNOSTIC_INCOMPLETE",
    "MECHANISM_SUPPORTED",
    "MECHANISM_FALSIFIED",
    "MECHANISM_INCONCLUSIVE",
    "REQUEST_DIAGNOSTIC_RUN",
    "REVISE_DIAGNOSIS",
]
MechanismDecisionType = Literal[
    "DIAGNOSTIC_COMPLETE",
    "DIAGNOSTIC_INCOMPLETE",
    "MECHANISM_SUPPORTED",
    "MECHANISM_FALSIFIED",
    "MECHANISM_INCONCLUSIVE",
    "REQUEST_DIAGNOSTIC_RUN",
    "REVISE_DIAGNOSIS",
]

# Training dynamics classification labels (deterministic + statistical)
TRAINING_DYNAMICS_CLASSIFICATIONS = [
    "UNDERFITTING",
    "OVERFITTING",
    "UNDER_OPTIMIZATION",
    "OVER_OPTIMIZATION",
    "LOSS_IMBALANCE",
    "GRADIENT_CONFLICT",
    "GRADIENT_EXPLOSION",
    "GRADIENT_VANISHING",
    "PLATEAU",
    "VALIDATION_REBOUND",
    "OSCILLATION",
    "STAGE_MISMATCH",
    "DATA_MISMATCH",
    "MODEL_CAPACITY_LIMIT",
    "RESOURCE_LIMIT",
    "UNKNOWN",
]


class MechanismHypothesis(BaseModel):
    """A causal mechanism hypothesis explaining observed training behavior."""
    hypothesis_id: str
    claim: str  # what mechanism explains the observation
    evidence_for: list[str] = Field(default_factory=list)
    evidence_against: list[str] = Field(default_factory=list)
    competing_explanations: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.3, ge=0.0, le=1.0)
    status: MechanismHypothesisStatus = "HYPOTHESIS"
    lineage: list[str] = Field(default_factory=list)  # experiment IDs
    affected_stage: str | None = None  # stage1/stage2/stage3
    affected_patterns: list[str] = Field(default_factory=list)
    falsification_condition: str = ""


class DiagnosticState(BaseModel):
    """Per-experiment diagnostic completeness state."""
    experiment_id: str
    diagnostic_status: DiagnosticStatus = "INSUFFICIENT_EVIDENCE"
    primary_mechanism: MechanismHypothesis | None = None
    competing_hypotheses: list[MechanismHypothesis] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    training_dynamics_classification: list[str] = Field(default_factory=list)
    failure_modes: list[str] = Field(default_factory=list)
    evidence_quality: Literal["HIGH", "MEDIUM", "LOW", "INSUFFICIENT"] = "INSUFFICIENT"


class DiagnosisReport(BaseModel):
    """Full mechanism diagnosis report (extends flat Diagnosis with structured analysis)."""
    experiment_id: str
    summary: str
    failure_mode: FailureMode = "UNKNOWN"
    findings: list[Finding] = Field(default_factory=list)
    risks: list[Finding] = Field(default_factory=list)
    next_hypotheses: list[str] = Field(default_factory=list)

    # Training dynamics (stage-by-stage)
    training_dynamics: dict[str, Any] = Field(default_factory=dict)

    # Loss analysis
    loss_analysis: dict[str, Any] = Field(default_factory=dict)

    # Gradient analysis (optional — only for deep diagnostic experiments)
    gradient_analysis: dict[str, Any] | None = None

    # Optimizer behavior
    optimizer_analysis: dict[str, Any] | None = None

    # Generalization: train vs val divergence
    generalization_analysis: dict[str, Any] = Field(default_factory=dict)

    # Sample-level: per-testcase deltas vs parent
    sample_analysis: dict[str, Any] = Field(default_factory=dict)

    # Resource health
    resource_analysis: dict[str, Any] = Field(default_factory=dict)

    # Mechanism hypotheses
    mechanism_hypotheses: list[MechanismHypothesis] = Field(default_factory=list)

    # Diagnostic state
    diagnostic_state: DiagnosticState | None = None

    # Confidence in the primary mechanism explanation (0-1)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)

    # Recommended next experiment type
    recommended_next_type: str = "DIAGNOSTIC_EXPERIMENT"

    created_at: str | None = None


# --------------------------------------------------------------------------- #
# Decision (Spec §15.1)
# --------------------------------------------------------------------------- #


class Decision(BaseModel):
    experiment_id: str
    decision: DecisionType
    reason: str
    evidence: list[str] = Field(default_factory=list)
    hypothesis_outcome: HypothesisOutcome | None = None
    next_experiment: dict[str, Any] | None = None
    decided_by: str = "decision_engine"
    created_at: str | None = None
    # M7: Mechanism diagnosis dimension (separate from model decision)
    diagnostic_state: DiagnosticState | None = None
    mechanism_decision: MechanismDecisionType | None = None


# --------------------------------------------------------------------------- #
# ResearchState / BestRun (Spec §18.5)
# --------------------------------------------------------------------------- #


class BestRun(BaseModel):
    experiment_id: str
    metrics: dict[str, float] = Field(default_factory=dict)
    commit: str | None = None
    single_seed: bool = False


class ResearchState(BaseModel):
    goal_id: str
    status: Literal["ACTIVE", "PAUSED", "TERMINATED", "COMPLETED"] = "ACTIVE"
    current_phase: str = "P0"
    best_run: BestRun | None = None
    best_single_observation: BestRun | None = None  # single-seed best (may be lucky)
    confirmed_best: BestRunV2 | None = None  # multi-seed confirmed
    final_best: BestRunV2 | None = None  # final verified best
    baseline_run: str | None = None
    current_experiment_id: str | None = None
    iterations_used: int = Field(default=0, ge=0)
    gpu_hours_used: float = Field(default=0.0, ge=0)
    no_improvement_rounds: int = Field(default=0, ge=0)
    blacklist: list[str] = Field(default_factory=list)
    pending_approvals: list[str] = Field(default_factory=list)
    last_decision: dict[str, Any] | None = None
    updated_at: str | None = None
    # M3 归因预算（Q10/Q11）：root_direction 标识被归因方向；attribution_rounds 为
    # 该方向已消耗的归因轮次（REVISION_PACKAGE +1，按方向独立，耗尽/对策有效归零）。
    root_direction: str | None = None
    attribution_rounds: int = Field(default=0, ge=0)


# --------------------------------------------------------------------------- #
# PermissionEnvelope (Spec §16.3)
# --------------------------------------------------------------------------- #


class PermissionEnvelope(BaseModel):
    action: str = "MODIFY_AND_RUN"
    allowed_paths: list[str] = Field(default_factory=list)
    denied_paths: list[str] = Field(default_factory=list)
    tool_permissions: list[str] = Field(default_factory=list)
    human_approval_required: bool = False
    approval_level: str | None = None
    stop_after: dict[str, Any] = Field(default_factory=dict)
    metric_policy: dict[str, Any] = Field(default_factory=dict)
    active_risk_level: str | None = None
    source_layers: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Phase System — Research Plan & Phase Manager (M4)
# --------------------------------------------------------------------------- #

PHASE_IDS = ["P0", "P1", "P2", "P3", "P4", "P5"]
PHASE_NAMES = {
    "P0": "Diagnosis & Baseline",
    "P1": "Architecture Optimization",
    "P2": "Training Strategy",
    "P3": "Loss Design",
    "P4": "Hyperparameter Optimization",
    "P5": "Robustness & Final Verification",
}
PHASE_ORDER = {pid: i for i, pid in enumerate(PHASE_IDS)}

# Each phase defines which experiment types are ALLOWED.
# Anything not in allowed is forbidden (hard constraint).
PHASE_ALLOWED_TYPES: dict[str, set[str]] = {
    "P0": {"BASELINE_REPRODUCTION", "REPRODUCIBILITY_CHECK", "ABLATION",
           "BUG_FIX", "RESOURCE_OPTIMIZATION", "DIAGNOSTIC_EXPERIMENT", "MECHANISM_ABLATION"},
    "P1": {"ARCHITECTURE_CHANGE", "ABLATION", "CONFIRMATION_RUN",
           "BUG_FIX", "RESOURCE_OPTIMIZATION", "DIAGNOSTIC_EXPERIMENT", "MECHANISM_ABLATION"},
    "P2": {"TRAINING_STRATEGY_CHANGE", "ABLATION", "CONFIRMATION_RUN",
           "BUG_FIX", "RESOURCE_OPTIMIZATION", "DIAGNOSTIC_EXPERIMENT", "MECHANISM_ABLATION"},
    "P3": {"LOSS_CHANGE", "ABLATION", "CONFIRMATION_RUN",
           "BUG_FIX", "RESOURCE_OPTIMIZATION", "DIAGNOSTIC_EXPERIMENT", "MECHANISM_ABLATION"},
    "P4": {"HYPERPARAMETER_SEARCH", "ABLATION", "CONFIRMATION_RUN",
           "BUG_FIX", "RESOURCE_OPTIMIZATION", "DIAGNOSTIC_EXPERIMENT", "MECHANISM_ABLATION"},
    "P5": {"CONFIRMATION_RUN", "REPRODUCIBILITY_CHECK",
           "BUG_FIX", "RESOURCE_OPTIMIZATION", "DIAGNOSTIC_EXPERIMENT", "MECHANISM_ABLATION"},
}

# Supporting calibration: limited parameter tuning allowed for fair comparison.
# Only active in P1, P2, P3.  Experiments must be tagged SUPPORTING_CALIBRATION.
SUPPORTING_CALIBRATION_SCOPE: dict[str, dict] = {
    "P1": {"max_experiments": 6, "allowed_params": ["stage3.lr"],
           "lr_values": [1e-4, 2e-4, 3e-4]},
    "P2": {"max_experiments": 4, "allowed_params": ["stage3.lr", "stage3.epochs"]},
    "P3": {"max_experiments": 4, "allowed_params": ["stage3.lr"]},
}

PHASE_FROZEN_DECISIONS: dict[str, list[str]] = {
    "P1": [],        # Architecture phase freezes nothing from P0 except baseline
    "P2": ["architecture"],  # Freeze architecture after P1
    "P3": ["architecture", "training_protocol"],  # Freeze arch + training
    "P4": ["architecture", "training_protocol", "loss_formulation"],
    "P5": ["architecture", "training_protocol", "loss_formulation",
           "hyperparameters"],
}


class PhaseGate(BaseModel):
    """Exit gate for a research phase — must all be satisfied."""
    phase: str
    required_experiments: int = Field(default=3, ge=1)
    required_confirmations: int = Field(default=1, ge=0)
    require_multi_seed: bool = False
    no_improvement_rounds: int = Field(default=2, ge=0)
    require_report: bool = True
    reviewer_approval: bool = False
    unresolved_hypotheses_max: int = Field(default=0, ge=0)


class PhaseConfig(BaseModel):
    """Configuration for one research phase."""
    id: str  # P0-P5
    name: str
    objective: list[str] = Field(default_factory=list)
    allowed_types: list[str] = Field(default_factory=list)
    forbidden_types: list[str] = Field(default_factory=list)
    frozen_decisions: list[str] = Field(default_factory=list)
    supporting_calibration: dict | None = None
    exit_gate: PhaseGate | None = None


class ResearchPlan(BaseModel):
    """Global research plan — the master state machine.

    Persisted as state/research_plan.yaml.  The phase_manager reads this to
    determine current phase, permissions, and exit conditions.
    """
    version: int = 1
    plan_id: str
    current_phase: str = "P0"
    domain: str = "ai_ilt"
    created_at: str | None = None
    updated_at: str | None = None
    phases: list[PhaseConfig] = Field(default_factory=list)
    phase_history: list[dict[str, Any]] = Field(default_factory=list)
    reopen_log: list[dict[str, Any]] = Field(default_factory=list)
    frozen_artifacts: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_phases(self) -> "ResearchPlan":
        ids = [p.id for p in self.phases]
        if len(ids) != len(set(ids)):
            raise ValueError("phase ids 不得重复")
        if self.current_phase not in ids and ids:
            raise ValueError(f"current_phase {self.current_phase} 不在 phases 中")
        return self


# Augment BestRun to distinguish single-seed observation vs confirmed best
class BestRunV2(BestRun):
    confidence: Literal["single_observation", "confirmed", "final"] = "single_observation"
    seed_count: int = Field(default=1, ge=1)
    mean_metrics: dict[str, float] = Field(default_factory=dict)
    std_metrics: dict[str, float] = Field(default_factory=dict)
    seed_ids: list[str] = Field(default_factory=list)


class ConfirmRun(BaseModel):
    """Multi-seed confirmation result."""
    candidate_id: str
    incumbent_id: str | None = None
    seeds: list[int] = Field(default_factory=list)
    paired_deltas: dict[int, dict[str, float]] = Field(default_factory=dict)
    mean_delta: dict[str, float] = Field(default_factory=dict)
    win_count: int = 0
    loss_count: int = 0
    promoted: bool = False


# --------------------------------------------------------------------------- #
# Experience Outcome (M4 — negative results are knowledge)
# --------------------------------------------------------------------------- #

EXPERIENCE_OUTCOMES = [
    "positive", "negative", "neutral", "invalid",
    "resource_failure", "inconclusive",
]

ExperienceOutcome = Literal[
    "positive", "negative", "neutral", "invalid",
    "resource_failure", "inconclusive",
]


# --------------------------------------------------------------------------- #
# RunSpec / RunResult (PRD §4.3 M8)
# --------------------------------------------------------------------------- #


class RunSpec(BaseModel):
    experiment_id: str
    workspace: str
    entrypoint: str
    config: str | None = None
    command_args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    resource_limits: dict[str, Any] = Field(
        default_factory=lambda: {"timeout_seconds": 3600, "max_gpu_memory_gb": 22}
    )
    backend: Literal["local", "ssh"] = "local"
    ssh_host: str | None = None
    ssh_user: str | None = None
    remote_path: str | None = None
    stdout_path: str | None = None
    stderr_path: str | None = None


class RunResult(BaseModel):
    experiment_id: str
    exit_code: int = -1
    status: Literal["COMPLETED", "CRASHED", "TIMEOUT", "OOM", "NAN", "INVALID"] = "COMPLETED"
    error_category: str | None = None
    stdout_path: str | None = None
    stderr_path: str | None = None
    duration_s: float = 0.0
    # 领域 metric_parser 可返回嵌套结构（per_testcase 列表 / finetuned dict），故放宽为 Any
    metrics: dict[str, Any] | None = None
    resource_usage: dict[str, Any] = Field(default_factory=dict)
