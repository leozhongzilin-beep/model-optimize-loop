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
# Strategic research planning
# --------------------------------------------------------------------------- #


class AssessmentProbe(BaseModel):
    probe_id: str
    title: str
    kind: Literal["BASELINE", "CURVE", "ERROR_DISTRIBUTION", "ABLATION", "STABILITY", "RESOURCE"]
    config: dict[str, Any] = Field(default_factory=dict)
    estimated_gpu_hours: float = Field(default=0.0, ge=0.0)
    required: bool = True


class AssessmentReport(BaseModel):
    assessment_id: str
    goal_id: str
    baseline_experiment_id: str | None = None
    baseline_metrics: dict[str, float] = Field(default_factory=dict)
    probe_results: dict[str, Any] = Field(default_factory=dict)
    history_summary: dict[str, Any] = Field(default_factory=dict)
    failure_modes: list[str] = Field(default_factory=list)
    opportunities: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    evidence_quality: float = Field(default=0.0, ge=0.0, le=1.0)
    created_at: str | None = None


class PlanCandidate(BaseModel):
    candidate_id: str
    direction_id: str
    sequence: int = Field(default=1, ge=1)
    experiment_type: ExperimentType
    changes: dict[str, Any] = Field(default_factory=dict)
    expected_metrics: dict[str, str] = Field(default_factory=dict)
    falsification_rules: list[dict[str, Any]] = Field(default_factory=list)
    estimated_gpu_hours: float = Field(default=0.0, ge=0.0)
    risk_level: RiskLevel = "L1"
    status: Literal["PLANNED", "READY", "RUNNING", "COMPLETED", "REJECTED", "BLOCKED", "CANCELLED"] = "PLANNED"
    parent_candidate_id: str | None = None


class ResearchDirection(BaseModel):
    direction_id: str
    title: str
    rationale: str
    hypothesis: str
    priority_score: float = Field(default=0.5, ge=0.0, le=1.0)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    status: Literal["PLANNED", "ACTIVE", "PAUSED", "EXHAUSTED", "CONFIRMING", "COMPLETED"] = "PLANNED"
    dependencies: list[str] = Field(default_factory=list)
    iteration_budget: int = Field(default=1, ge=1)
    iterations_spent: int = Field(default=0, ge=0)
    success_criteria: str = ""
    failure_criteria: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    candidates: list[PlanCandidate] = Field(default_factory=list)

    @model_validator(mode="after")
    def _candidate_direction_matches(self) -> "ResearchDirection":
        ids = [c.candidate_id for c in self.candidates]
        if len(ids) != len(set(ids)):
            raise ValueError("candidate_id must be unique inside a direction")
        if any(c.direction_id != self.direction_id for c in self.candidates):
            raise ValueError("candidate.direction_id must match its parent direction")
        if self.iterations_spent > self.iteration_budget:
            raise ValueError("iterations_spent cannot exceed iteration_budget")
        return self


class PlanStage(BaseModel):
    stage_id: str
    order: int = Field(ge=1)
    objective: str
    direction_ids: list[str] = Field(default_factory=list)
    entry_conditions: list[str] = Field(default_factory=list)
    exit_conditions: list[str] = Field(default_factory=list)
    iteration_budget: int = Field(default=1, ge=1)
    iterations_spent: int = Field(default=0, ge=0)
    status: Literal["PLANNED", "ACTIVE", "COMPLETED", "PAUSED"] = "PLANNED"


class PlanReviewPolicy(BaseModel):
    fixed_interval_rounds: int = Field(default=4, ge=1)
    no_improvement_rounds: int = Field(default=2, ge=1)
    review_on_evidence_conflict: bool = True
    review_on_direction_exhaustion: bool = True


class ResearchPlan(BaseModel):
    plan_id: str
    goal_id: str
    version: int = Field(default=1, ge=1)
    parent_version: int | None = Field(default=None, ge=1)
    horizon: int = Field(default=20, ge=1)
    baseline_assessment_id: str
    current_stage_id: str | None = None
    current_direction_id: str | None = None
    review_policy: PlanReviewPolicy = Field(default_factory=PlanReviewPolicy)
    stages: list[PlanStage]
    directions: list[ResearchDirection]
    status: Literal["DRAFT", "ACTIVE", "WAITING_APPROVAL", "PAUSED", "COMPLETED", "CANCELLED"] = "DRAFT"
    created_at: str | None = None
    updated_at: str | None = None

    @model_validator(mode="after")
    def _check_plan_graph(self) -> "ResearchPlan":
        stage_ids = [s.stage_id for s in self.stages]
        direction_ids = [d.direction_id for d in self.directions]
        if len(stage_ids) != len(set(stage_ids)):
            raise ValueError("stage_id must be unique")
        if len(direction_ids) != len(set(direction_ids)):
            raise ValueError("direction_id must be unique")
        known = set(direction_ids)
        for stage in self.stages:
            unknown = set(stage.direction_ids) - known
            if unknown:
                raise ValueError(f"stage references unknown directions: {sorted(unknown)}")
        for direction in self.directions:
            unknown = set(direction.dependencies) - known
            if unknown:
                raise ValueError(f"direction references unknown dependencies: {sorted(unknown)}")
        if self.current_stage_id and self.current_stage_id not in set(stage_ids):
            raise ValueError("current_stage_id is not present in stages")
        if self.current_direction_id and self.current_direction_id not in known:
            raise ValueError("current_direction_id is not present in directions")
        if self.version > 1 and self.parent_version is None:
            raise ValueError("plan version > 1 requires parent_version")
        return self


class DirectionReviewSummary(BaseModel):
    direction_id: str
    experiments: int = Field(default=0, ge=0)
    successes: int = Field(default=0, ge=0)
    failures: int = Field(default=0, ge=0)
    success_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    primary_delta_mean: float | None = None
    gpu_hours: float = Field(default=0.0, ge=0.0)
    recommendation: Literal["PROMOTE", "KEEP", "DEPRIORITIZE", "PAUSE", "EXHAUST", "CONFIRM"] = "KEEP"
    evidence: list[str] = Field(default_factory=list)


class StrategicReviewReport(BaseModel):
    review_id: str
    plan_id: str
    plan_version: int = Field(ge=1)
    trigger: Literal["FIXED_INTERVAL", "NO_IMPROVEMENT", "EVIDENCE_CONFLICT", "DIRECTION_EXHAUSTED", "MANUAL"]
    covered_experiments: list[str] = Field(default_factory=list)
    metric_summary: dict[str, Any] = Field(default_factory=dict)
    direction_summaries: list[DirectionReviewSummary] = Field(default_factory=list)
    failure_summary: dict[str, int] = Field(default_factory=dict)
    budget_summary: dict[str, float] = Field(default_factory=dict)
    evidence_quality: float = Field(default=0.0, ge=0.0, le=1.0)
    plan_health: dict[str, Any] = Field(default_factory=dict)
    recommended_changes: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    approval_required: bool = False
    created_at: str | None = None


class PlanRevisionProposal(BaseModel):
    proposal_id: str
    plan_id: str
    from_version: int = Field(ge=1)
    evidence_refs: list[str] = Field(default_factory=list)
    direction_changes: list[dict[str, Any]] = Field(default_factory=list)
    stage_changes: list[dict[str, Any]] = Field(default_factory=list)
    candidate_changes: list[dict[str, Any]] = Field(default_factory=list)
    rationale: str
    expected_outcome: dict[str, str] = Field(default_factory=dict)
    falsification_rules: list[dict[str, Any]] = Field(default_factory=list)
    change_scope: Literal["DIRECTION_INTERNAL", "DIRECTION_PORTFOLIO", "GOAL_OR_CONTRACT", "BUDGET_EXPANSION"] = "DIRECTION_INTERNAL"
    approval_required: bool = False
    created_at: str | None = None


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
    plan_id: str | None = None
    plan_version: int | None = Field(default=None, ge=1)
    stage_id: str | None = None
    direction_id: str | None = None
    candidate_id: str | None = None
    sequence: int | None = Field(default=None, ge=1)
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
    plan_id: str | None = None
    plan_version: int | None = Field(default=None, ge=1)
    stage_id: str | None = None
    direction_id: str | None = None
    candidate_id: str | None = None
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
    best_run: BestRun | None = None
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
    plan_id: str | None = None
    plan_version: int | None = Field(default=None, ge=1)
    current_stage_id: str | None = None
    current_direction_id: str | None = None
    rounds_since_review: int = Field(default=0, ge=0)
    last_review_id: str | None = None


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
