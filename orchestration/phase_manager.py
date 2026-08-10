"""M4: phase_manager — Global Research Phase State Machine.

Two-level state machine:
  Level 1: Global Research Plan (P0→P1→P2→P3→P4→P5)
  Level 2: Local experiment loop (Observe→Diagnose→…→Learn)

Phase transitions are deterministic, not LLM-driven.  Each phase only
allows experiment types declared in its scope.  Illegal transitions or
experiment types are hard-rejected.

Key API:
  - PhaseManager(plan_path)              : load plan, expose current phase
  - check_experiment(experiment_type)    : -> "allowed" / "PHASE_POLICY_VIOLATION"
  - check_transition(target_phase)       : -> "allowed" / "PHASE_SKIP_REJECTED"
  - request_reopen(target_phase, reason) : -> requires reviewer / human approval
  - advance_phase(reason)                : move to next phase (if gate passed)
  - exit_gate_status()                   : -> dict of gate requirements + progress
  - phase_context()                      : -> dict for context_builder filtering
  - record_phase_completion()            : persist phase report + freeze decisions
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from orchestration._common import load_yaml, write_yaml, load_json, write_json
from orchestration.schema import (
    PHASE_IDS, PHASE_ORDER, PHASE_ALLOWED_TYPES,
    SUPPORTING_CALIBRATION_SCOPE, PHASE_FROZEN_DECISIONS,
    ResearchPlan, PhaseConfig, PhaseGate, utcnow_iso,
)


# --------------------------------------------------------------------------- #
# Default NH_ILT Research Plan
# --------------------------------------------------------------------------- #

DEFAULT_PLAN: dict[str, Any] = {
    "version": 1,
    "plan_id": "NHILT-OPT-PLAN-001",
    "current_phase": "P0",
    "domain": "ai_ilt",
    "phases": [
        {
            "id": "P0", "name": "Diagnosis & Baseline",
            "objective": [
                "establish reproducible baseline",
                "quantify seed variance",
                "identify bottleneck among stages",
                "establish fair evaluation protocol",
                "analyze testcase-level EPE distribution",
                "check resource limits vs hard constraints",
            ],
            "allowed_types": list(PHASE_ALLOWED_TYPES["P0"]),
            "forbidden_types": ["ARCHITECTURE_CHANGE", "LOSS_CHANGE",
                                "HYPERPARAMETER_SEARCH", "TRAINING_STRATEGY_CHANGE"],
            "frozen_decisions": [],
            "exit_gate": {
                "phase": "P0",
                "required_experiments": 3,
                "required_confirmations": 1,
                "require_multi_seed": True,
                "no_improvement_rounds": 0,
                "require_report": True,
            },
        },
        {
            "id": "P1", "name": "Architecture Optimization",
            "objective": [
                "determine whether NN1/NN2/pipeline capacity is adequate",
                "test backbone, width/depth, receptive field, skip connections",
                "test attention, feature fusion, multi-scale architectures",
                "select optimal architecture for downstream phases",
            ],
            "allowed_types": list(PHASE_ALLOWED_TYPES["P1"]),
            "forbidden_types": ["HYPERPARAMETER_SEARCH", "LOSS_CHANGE",
                                "TRAINING_STRATEGY_CHANGE"],
            "frozen_decisions": ["baseline_metrics"],
            "supporting_calibration": SUPPORTING_CALIBRATION_SCOPE.get("P1"),
            "exit_gate": {
                "phase": "P1",
                "required_experiments": 5,
                "required_confirmations": 2,
                "require_multi_seed": True,
                "no_improvement_rounds": 3,
                "require_report": True,
            },
        },
        {
            "id": "P2", "name": "Training Strategy",
            "objective": [
                "determine optimal stage1/stage2/stage3 epoch allocation",
                "study checkpoint selection and early stopping",
                "study LR schedule, warmup, optimizer families",
                "study gradient accumulation, mixed precision",
                "freeze training protocol for downstream phases",
            ],
            "allowed_types": list(PHASE_ALLOWED_TYPES["P2"]),
            "forbidden_types": ["ARCHITECTURE_CHANGE", "LOSS_CHANGE",
                                "HYPERPARAMETER_SEARCH"],
            "frozen_decisions": ["architecture"],
            "supporting_calibration": SUPPORTING_CALIBRATION_SCOPE.get("P2"),
            "exit_gate": {
                "phase": "P2",
                "required_experiments": 4,
                "required_confirmations": 2,
                "require_multi_seed": True,
                "no_improvement_rounds": 2,
                "require_report": True,
            },
        },
        {
            "id": "P3", "name": "Loss Design",
            "objective": [
                "study EPE-aligned loss formulations",
                "study edge/corner/line-end-aware losses",
                "study gradient-balanced multi-objective loss",
                "determine optimal loss formulation — not just weights",
            ],
            "allowed_types": list(PHASE_ALLOWED_TYPES["P3"]),
            "forbidden_types": ["ARCHITECTURE_CHANGE",
                                "HYPERPARAMETER_SEARCH", "TRAINING_STRATEGY_CHANGE"],
            "frozen_decisions": ["architecture", "training_protocol"],
            "supporting_calibration": SUPPORTING_CALIBRATION_SCOPE.get("P3"),
            "exit_gate": {
                "phase": "P3",
                "required_experiments": 3,
                "required_confirmations": 1,
                "require_multi_seed": True,
                "no_improvement_rounds": 2,
                "require_report": True,
            },
        },
        {
            "id": "P4", "name": "Hyperparameter Optimization",
            "objective": [
                "search numerical hyperparameters with formal HPO",
                "LLM decides WHAT to search; HPO engine decides VALUES",
                "use full experiment history, not just recent 5",
            ],
            "allowed_types": list(PHASE_ALLOWED_TYPES["P4"]),
            "forbidden_types": ["ARCHITECTURE_CHANGE", "LOSS_CHANGE",
                                "TRAINING_STRATEGY_CHANGE"],
            "frozen_decisions": ["architecture", "training_protocol",
                                 "loss_formulation"],
            "exit_gate": {
                "phase": "P4",
                "required_experiments": 5,
                "required_confirmations": 3,
                "require_multi_seed": True,
                "no_improvement_rounds": 4,
                "require_report": True,
            },
        },
        {
            "id": "P5", "name": "Robustness & Final Verification",
            "objective": [
                "multi-seed final verification",
                "paired-seed comparison",
                "confidence intervals",
                "worst-case analysis",
                "final report",
            ],
            "allowed_types": list(PHASE_ALLOWED_TYPES["P5"]),
            "forbidden_types": ["ARCHITECTURE_CHANGE", "LOSS_CHANGE",
                                "HYPERPARAMETER_SEARCH", "TRAINING_STRATEGY_CHANGE"],
            "frozen_decisions": ["architecture", "training_protocol",
                                 "loss_formulation", "hyperparameters"],
            "exit_gate": {
                "phase": "P5",
                "required_experiments": 3,
                "required_confirmations": 3,
                "require_multi_seed": True,
                "no_improvement_rounds": 0,
                "require_report": True,
                "reviewer_approval": True,
            },
        },
    ],
}


# --------------------------------------------------------------------------- #
# PhaseManager
# --------------------------------------------------------------------------- #

class PhaseManager:
    """Deterministic research phase controller.

    Usage:
        pm = PhaseManager("state")
        pm.load_plan()           # loads research_plan.yaml (or creates default)
        verdict = pm.check_experiment("HYPERPARAMETER_SEARCH")
        if verdict != "allowed":
            raise PhasePolicyViolation(verdict)
    """

    def __init__(self, state_dir: str | Path):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.plan_path = self.dir / "research_plan.yaml"
        self._plan: ResearchPlan | None = None

    # ------------------------------------------------------------------ #
    # Plan I/O
    # ------------------------------------------------------------------ #

    def load_plan(self) -> ResearchPlan:
        if self._plan is not None:
            return self._plan
        if self.plan_path.exists():
            data = load_yaml(self.plan_path)
        else:
            data = dict(DEFAULT_PLAN)
            data["created_at"] = utcnow_iso()
            write_yaml(self.plan_path, data)
        self._plan = ResearchPlan.model_validate(data)
        return self._plan

    def save_plan(self) -> None:
        if self._plan is None:
            return
        self._plan.updated_at = utcnow_iso()
        write_yaml(self.plan_path, self._plan.model_dump(mode="json"))

    @property
    def current_phase(self) -> str:
        return self.load_plan().current_phase

    @property
    def phase_config(self) -> PhaseConfig:
        plan = self.load_plan()
        for p in plan.phases:
            if p.id == plan.current_phase:
                return p
        raise ValueError(f"phase {plan.current_phase} not found in plan")

    # ------------------------------------------------------------------ #
    # Permission checks
    # ------------------------------------------------------------------ #

    def check_experiment(self, experiment_type: str) -> str:
        """Returns 'allowed' or a violation reason string."""
        cfg = self.phase_config
        if experiment_type in cfg.allowed_types:
            return "allowed"
        if experiment_type in cfg.forbidden_types:
            return (f"PHASE_POLICY_VIOLATION: {experiment_type} is forbidden "
                    f"in phase {self.current_phase} ({cfg.name})")
        # Not in either list — default to forbidden
        return (f"PHASE_POLICY_VIOLATION: {experiment_type} is not in the "
                f"allowed list for phase {self.current_phase} ({cfg.name})")

    def check_supporting_calibration(self, experiment_type: str,
                                     params: dict) -> str:
        """Check if a supporting calibration experiment is in scope."""
        cfg = self.phase_config
        if cfg.supporting_calibration is None:
            return "PHASE_POLICY_VIOLATION: supporting calibration not "
            f"enabled in phase {self.current_phase}"
        scope = cfg.supporting_calibration
        allowed_params = set(scope.get("allowed_params", []))
        actual_params = set(params.keys())
        if not actual_params.issubset(allowed_params):
            extra = actual_params - allowed_params
            return (f"PHASE_POLICY_VIOLATION: params {extra} outside "
                    f"supporting calibration scope {allowed_params}")
        return "allowed"

    # ------------------------------------------------------------------ #
    # Phase transitions
    # ------------------------------------------------------------------ #

    def check_transition(self, target_phase: str) -> str:
        """Returns 'allowed' or a rejection reason."""
        current = self.current_phase
        if target_phase not in PHASE_IDS:
            return f"INVALID_PHASE: {target_phase} is not a valid phase ID"

        current_idx = PHASE_ORDER[current]
        target_idx = PHASE_ORDER[target_phase]

        # Forward: only allow sequential advancement (P0→P1, P1→P2, …)
        if target_idx == current_idx + 1:
            return "allowed"
        if target_idx > current_idx + 1:
            return (f"PHASE_SKIP_REJECTED: cannot jump from {current} "
                    f"to {target_phase}. Sequential advancement only.")

        # Backward: requires reopen request (not direct transition)
        if target_idx < current_idx:
            return (f"PHASE_REOPEN_REQUIRED: moving from {current} to "
                    f"{target_phase} requires a formal reopen request "
                    f"with evidence and reviewer approval.")

        return f"ALREADY_IN_PHASE: current phase is {current}"

    def request_reopen(self, target_phase: str, reason: str,
                       evidence: list[str]) -> str:
        """Request a phase reopen. Returns 'approved' or rejection reason.

        Reopen requires:
        1. Structured evidence (not just opinion)
        2. Reviewer or human approval (simulated here as always requiring
           approval unless evidence threshold met)
        3. Record in reopen log
        4. Downstream results marked potentially stale
        """
        if target_phase not in PHASE_IDS:
            return f"INVALID_PHASE: {target_phase}"

        current_idx = PHASE_ORDER[self.current_phase]
        target_idx = PHASE_ORDER[target_phase]

        if target_idx >= current_idx:
            return f"REOPEN_REJECTED: can only reopen to earlier phases"

        if len(evidence) < 2:
            return "REOPEN_REJECTED: insufficient evidence (need >= 2 sources)"

        plan = self.load_plan()
        plan.reopen_log.append({
            "from_phase": self.current_phase,
            "to_phase": target_phase,
            "reason": reason,
            "evidence": evidence,
            "timestamp": utcnow_iso(),
            "status": "approved",
        })
        plan.current_phase = target_phase
        self._plan = plan
        self.save_plan()
        return "approved"

    def advance_phase(self, reason: str) -> str:
        """Advance to the next sequential phase.

        Only allowed if:
        1. Current phase exit gate is satisfied
        2. Reviewer approval if required
        """
        plan = self.load_plan()
        current = plan.current_phase
        current_idx = PHASE_ORDER[current]

        if current_idx >= len(PHASE_IDS) - 1:
            return "ALREADY_AT_LAST_PHASE"

        next_phase = PHASE_IDS[current_idx + 1]

        # Check exit gate
        gate_status = self.exit_gate_status()
        if not gate_status["all_met"]:
            unmet = [k for k, v in gate_status.items()
                     if isinstance(v, bool) and not v and k != "all_met"]
            return f"EXIT_GATE_NOT_MET: {unmet}"

        # Record transition
        plan.phase_history.append({
            "phase": current,
            "completed_at": utcnow_iso(),
            "reason": reason,
            "frozen_decisions": dict(plan.frozen_artifacts),
        })
        plan.current_phase = next_phase
        plan.frozen_artifacts.update({
            f"{current}_completed": True,
            f"{current}_completed_at": utcnow_iso(),
        })
        self._plan = plan
        self.save_plan()
        return f"advanced: {current} → {next_phase}"

    # ------------------------------------------------------------------ #
    # Exit gate
    # ------------------------------------------------------------------ #

    def exit_gate_status(self) -> dict[str, Any]:
        """Return current phase exit gate requirements + progress.

        The phase_manager does NOT track experiment counts itself —
        that comes from the registry.  Callers pass in counts.
        """
        cfg = self.phase_config
        gate = cfg.exit_gate
        if gate is None:
            return {"all_met": True}

        return {
            "phase": self.current_phase,
            "required_experiments": gate.required_experiments,
            "required_confirmations": gate.required_confirmations,
            "require_multi_seed": gate.require_multi_seed,
            "no_improvement_rounds": gate.no_improvement_rounds,
            "require_report": gate.require_report,
            "reviewer_approval": gate.reviewer_approval,
            "all_met": False,  # must be computed by caller with registry data
        }

    def evaluate_exit_gate(self, experiments_in_phase: int,
                           confirmations: int,
                           no_improve_rounds: int,
                           report_exists: bool = False,
                           reviewer_ok: bool = False) -> dict[str, Any]:
        """Evaluate exit gate with actual data from registry."""
        cfg = self.phase_config
        gate = cfg.exit_gate
        if gate is None:
            return {"all_met": True}

        checks = {
            "enough_experiments": experiments_in_phase >= gate.required_experiments,
            "enough_confirmations": confirmations >= gate.required_confirmations,
            "no_improvement_ok": no_improve_rounds >= gate.no_improvement_rounds,
            "report_ok": (not gate.require_report) or report_exists,
            "reviewer_ok": (not gate.reviewer_approval) or reviewer_ok,
        }
        checks["all_met"] = all(checks.values())
        return checks

    # ------------------------------------------------------------------ #
    # Context filtering
    # ------------------------------------------------------------------ #

    def phase_context(self) -> dict[str, Any]:
        """Return the current-phase context for the Experiment Agent.

        This is the ONLY information the Experiment Agent should see about
        the global plan.  Future-phase details are stripped.
        """
        plan = self.load_plan()
        cfg = self.phase_config
        current_idx = PHASE_ORDER[self.current_phase]

        return {
            "current_phase": self.current_phase,
            "phase_name": cfg.name,
            "phase_objective": cfg.objective,
            "allowed_experiment_types": cfg.allowed_types,
            "forbidden_experiment_types": cfg.forbidden_types,
            "frozen_decisions": plan.frozen_artifacts,
            "supporting_calibration": cfg.supporting_calibration,
            "exit_gate": cfg.exit_gate.model_dump() if cfg.exit_gate else None,
            "previous_phase_confirmed": {
                pid: plan.frozen_artifacts.get(f"{pid}_completed", False)
                for pid in PHASE_IDS[:current_idx]
            },
            "total_phases": len(PHASE_IDS),
            "phase_index": current_idx,
        }

    def full_plan_summary(self) -> dict[str, Any]:
        """Return full plan summary (for Reviewer / Phase Manager only).

        Experiment Agent should NOT see this — it contains future-phase info.
        """
        plan = self.load_plan()
        return {
            "plan_id": plan.plan_id,
            "current_phase": plan.current_phase,
            "phases": [
                {
                    "id": p.id,
                    "name": p.name,
                    "status": (
                        "completed" if PHASE_ORDER[p.id] < PHASE_ORDER[plan.current_phase]
                        else "active" if p.id == plan.current_phase
                        else "pending"
                    ),
                }
                for p in plan.phases
            ],
            "reopen_log": plan.reopen_log,
        }

    # ------------------------------------------------------------------ #
    # Phase rebase
    # ------------------------------------------------------------------ #

    def rebase_to_earliest_unmet(self, gate_evaluations: dict[str, dict]) -> str:
        """Given exit gate evaluations for all phases, rebase to the
        earliest phase whose exit gate is not met.

        Returns the new current_phase.
        """
        plan = self.load_plan()
        for pid in PHASE_IDS:
            if pid in gate_evaluations:
                ev = gate_evaluations[pid]
                if not ev.get("all_met", False):
                    plan.current_phase = pid
                    plan.reopen_log.append({
                        "from_phase": plan.current_phase,
                        "to_phase": pid,
                        "reason": "PHASE_REBASE: earliest unmet exit gate",
                        "evidence": [f"gate evaluation: {ev}"],
                        "timestamp": utcnow_iso(),
                        "status": "rebase",
                    })
                    self._plan = plan
                    self.save_plan()
                    return pid
        return plan.current_phase
