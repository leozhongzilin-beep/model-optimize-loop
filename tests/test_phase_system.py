"""Test Phase System — schema, manager, gates, context filtering, preflight enforcement."""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

# Ensure the optimizer package is importable
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestration.schema import (
    ResearchPlan, PhaseConfig, PhaseGate, ResearchState, BestRun, BestRunV2,
    PHASE_IDS, PHASE_ORDER, PHASE_ALLOWED_TYPES, SUPPORTING_CALIBRATION_SCOPE,
)
from orchestration.phase_manager import PhaseManager, DEFAULT_PLAN
from orchestration._common import write_yaml, load_yaml


# --------------------------------------------------------------------------- #
# 1. Schema Validation
# --------------------------------------------------------------------------- #

class TestPhaseSchema:
    def test_phase_config_valid(self):
        cfg = PhaseConfig(id="P1", name="Architecture",
                          allowed_types=["ARCHITECTURE_CHANGE", "ABLATION"],
                          forbidden_types=["HYPERPARAMETER_SEARCH"])
        assert cfg.id == "P1"
        assert "ARCHITECTURE_CHANGE" in cfg.allowed_types

    def test_research_plan_valid(self):
        plan = ResearchPlan.model_validate(DEFAULT_PLAN)
        assert plan.plan_id == "NHILT-OPT-PLAN-001"
        assert plan.current_phase == "P0"
        assert len(plan.phases) == 6

    def test_invalid_current_phase_rejected(self):
        data = dict(DEFAULT_PLAN)
        data["current_phase"] = "P99"
        with pytest.raises(Exception):
            ResearchPlan.model_validate(data)

    def test_default_plan_has_all_phases(self):
        plan = ResearchPlan.model_validate(DEFAULT_PLAN)
        assert [p.id for p in plan.phases] == PHASE_IDS

    def test_phase_allowed_types_non_empty(self):
        for pid in PHASE_IDS:
            assert pid in PHASE_ALLOWED_TYPES
            assert len(PHASE_ALLOWED_TYPES[pid]) > 0

    def test_research_state_has_phase_field(self):
        state = ResearchState(goal_id="test")
        assert state.current_phase == "P0"
        assert state.best_single_observation is None
        assert state.confirmed_best is None
        assert state.final_best is None


# --------------------------------------------------------------------------- #
# 2. Phase Manager — Permission Checks
# --------------------------------------------------------------------------- #

class TestPhasePermissions:
    @pytest.fixture
    def pm(self, tmp_path):
        """PhaseManager with a temp state dir."""
        d = tmp_path / "state"
        d.mkdir()
        return PhaseManager(d)

    def test_default_starts_at_p0(self, pm):
        pm.load_plan()
        assert pm.current_phase == "P0"

    def test_baseline_allowed_in_p0(self, pm):
        pm.load_plan()
        assert pm.check_experiment("BASELINE_REPRODUCTION") == "allowed"

    def test_hpo_forbidden_in_p0(self, pm):
        pm.load_plan()
        verdict = pm.check_experiment("HYPERPARAMETER_SEARCH")
        assert "PHASE_POLICY_VIOLATION" in verdict

    def test_architecture_forbidden_in_p0(self, pm):
        pm.load_plan()
        verdict = pm.check_experiment("ARCHITECTURE_CHANGE")
        assert "PHASE_POLICY_VIOLATION" in verdict

    def test_loss_forbidden_in_p0(self, pm):
        pm.load_plan()
        verdict = pm.check_experiment("LOSS_CHANGE")
        assert "PHASE_POLICY_VIOLATION" in verdict

    def test_unknown_type_default_forbidden(self, pm):
        pm.load_plan()
        verdict = pm.check_experiment("IMAGINARY_TYPE")
        assert "PHASE_POLICY_VIOLATION" in verdict


# --------------------------------------------------------------------------- #
# 3. Phase Transitions
# --------------------------------------------------------------------------- #

class TestPhaseTransitions:
    @pytest.fixture
    def pm(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        return PhaseManager(d)

    def test_sequential_advance_allowed(self, pm):
        pm.load_plan()
        assert pm.check_transition("P1") == "allowed"

    def test_skip_phase_rejected(self, pm):
        pm.load_plan()
        verdict = pm.check_transition("P4")
        assert "PHASE_SKIP_REJECTED" in verdict

    def test_backward_requires_reopen(self, pm):
        # First advance to P1
        plan = pm.load_plan()
        plan.current_phase = "P1"
        pm._plan = plan
        pm.save_plan()
        verdict = pm.check_transition("P0")
        assert "PHASE_REOPEN_REQUIRED" in verdict

    def test_reopen_with_evidence(self, pm):
        plan = pm.load_plan()
        plan.current_phase = "P2"
        pm._plan = plan
        pm.save_plan()
        result = pm.request_reopen("P1", "found architecture bottleneck",
                                    ["evidence1", "evidence2"])
        assert result == "approved"
        assert pm.current_phase == "P1"

    def test_reopen_without_evidence_rejected(self, pm):
        plan = pm.load_plan()
        plan.current_phase = "P2"
        pm._plan = plan
        pm.save_plan()
        result = pm.request_reopen("P1", "just guessing", ["only_one"])
        assert "REJECTED" in result

    def test_advance_without_gate_fails(self, pm):
        pm.load_plan()
        result = pm.advance_phase("test")
        assert "EXIT_GATE_NOT_MET" in result


# --------------------------------------------------------------------------- #
# 4. Exit Gate
# --------------------------------------------------------------------------- #

class TestExitGate:
    @pytest.fixture
    def pm(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        return PhaseManager(d)

    def test_gate_requires_experiments(self, pm):
        pm.load_plan()
        gate = pm.exit_gate_status()
        assert gate["phase"] == "P0"
        assert gate["required_experiments"] == 3

    def test_evaluate_gate_not_met(self, pm):
        pm.load_plan()
        result = pm.evaluate_exit_gate(experiments_in_phase=1, confirmations=0,
                                        no_improve_rounds=0)
        assert not result["all_met"]
        assert not result["enough_experiments"]

    def test_evaluate_gate_met(self, pm):
        pm.load_plan()
        result = pm.evaluate_exit_gate(experiments_in_phase=3, confirmations=1,
                                        no_improve_rounds=0, report_exists=True)
        assert result["all_met"]


# --------------------------------------------------------------------------- #
# 5. Phase Context Filtering
# --------------------------------------------------------------------------- #

class TestPhaseContext:
    @pytest.fixture
    def pm(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        return PhaseManager(d)

    def test_context_contains_current_phase(self, pm):
        pm.load_plan()
        ctx = pm.phase_context()
        assert ctx["current_phase"] == "P0"
        assert ctx["phase_name"] == "Diagnosis & Baseline"
        assert "BASELINE_REPRODUCTION" in ctx["allowed_experiment_types"]

    def test_context_excludes_future_info(self, pm):
        pm.load_plan()
        ctx = pm.phase_context()
        # Phase context should NOT contain future-phase experiment types
        assert "HYPERPARAMETER_SEARCH" in ctx["forbidden_experiment_types"]

    def test_context_shows_frozen_decisions(self, pm):
        plan = pm.load_plan()
        plan.frozen_artifacts["P0_completed"] = True
        pm._plan = plan
        pm.save_plan()
        ctx = pm.phase_context()
        assert ctx["frozen_decisions"]["P0_completed"] is True

    def test_full_plan_summary_visible(self, pm):
        pm.load_plan()
        summary = pm.full_plan_summary()
        assert len(summary["phases"]) == 6
        assert summary["phases"][0]["status"] == "active"  # P0
        assert summary["phases"][5]["status"] == "pending"  # P5


# --------------------------------------------------------------------------- #
# 6. Supporting Calibration
# --------------------------------------------------------------------------- #

class TestSupportingCalibration:
    @pytest.fixture
    def pm(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        # Advance to P1 to test calibration
        pm2 = PhaseManager(d)
        pm2.load_plan()
        plan = pm2.load_plan()
        plan.current_phase = "P1"
        pm2._plan = plan
        pm2.save_plan()
        return pm2

    def test_calibration_in_scope_params(self, pm):
        result = pm.check_supporting_calibration(
            "ARCHITECTURE_CHANGE", {"stage3.lr": 2e-4})
        assert result == "allowed"

    def test_calibration_out_of_scope_params(self, pm):
        result = pm.check_supporting_calibration(
            "ARCHITECTURE_CHANGE", {"w_pvb": 0.5})
        assert "PHASE_POLICY_VIOLATION" in result


# --------------------------------------------------------------------------- #
# 7. BestRunV2 — Multi-seed distinction
# --------------------------------------------------------------------------- #

class TestBestRunV2:
    def test_single_observation(self):
        br = BestRunV2(experiment_id="EXP-001", metrics={"EPE": 4.9},
                       confidence="single_observation", seed_count=1)
        assert br.confidence == "single_observation"
        assert not br.seed_count > 1

    def test_confirmed_best(self):
        br = BestRunV2(experiment_id="EXP-002", metrics={"EPE": 5.6},
                       confidence="confirmed", seed_count=4,
                       mean_metrics={"EPE": 5.7}, std_metrics={"EPE": 0.5},
                       seed_ids=["EXP-002","EXP-002-s2","EXP-002-s3","EXP-002-s4"])
        assert br.confidence == "confirmed"
        assert br.seed_count == 4
        assert br.mean_metrics["EPE"] == 5.7
        assert abs(br.std_metrics["EPE"] - 0.5) < 0.01


# --------------------------------------------------------------------------- #
# 8. Phase Rebase
# --------------------------------------------------------------------------- #

class TestPhaseRebase:
    @pytest.fixture
    def pm(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        return PhaseManager(d)

    def test_rebase_to_earliest_unmet(self, pm):
        pm.load_plan()
        # P0 not met, P1 met — should rebase to P0
        evals = {
            "P0": {"all_met": False},
            "P1": {"all_met": True},
        }
        new_phase = pm.rebase_to_earliest_unmet(evals)
        assert new_phase == "P0"
        assert pm.current_phase == "P0"

    def test_rebase_all_met_stays(self, pm):
        pm.load_plan()
        evals = {f"P{i}": {"all_met": True} for i in range(6)}
        new_phase = pm.rebase_to_earliest_unmet(evals)
        assert new_phase == "P0"  # stays at current since all met


# --------------------------------------------------------------------------- #
# 9. Integration: Preflight Phase Check
# --------------------------------------------------------------------------- #

class TestPreflightPhaseCheck:
    def test_phase_check_in_preflight(self, tmp_path):
        """Verify preflight includes phase policy check."""
        from orchestration.preflight import Preflight
        from orchestration.phase_manager import PhaseManager

        d = tmp_path / "state"
        d.mkdir(parents=True)
        # Need minimal framework structure for Preflight
        (tmp_path / "constitution").mkdir(exist_ok=True)
        write_yaml(tmp_path / "constitution" / "immutable_paths.yaml", {"deny_write": [], "allow_write": ["**"]})
        write_yaml(tmp_path / "constitution" / "protected_symbols.yaml", {"protected_symbols": []})
        write_yaml(tmp_path / "constitution" / "evaluation_contract.yaml", {"contract_files": []})
        (tmp_path / "policies" / "domain").mkdir(parents=True, exist_ok=True)
        write_yaml(tmp_path / "policies" / "domain" / "ai_ilt.yaml", {"repo_root": ".."})

        pm = PhaseManager(d)
        pm.load_plan()

        pf = Preflight(tmp_path, domain_repo_root=tmp_path, phase_manager=pm)
        result = pf._check_phase_policy("HYPERPARAMETER_SEARCH")
        assert result["status"] == "FAIL"
        assert "PHASE_POLICY_VIOLATION" in result["detail"]

        result2 = pf._check_phase_policy("BASELINE_REPRODUCTION")
        assert result2["status"] == "PASS"


# --------------------------------------------------------------------------- #
# 10. Plan Persistence
# --------------------------------------------------------------------------- #

class TestPlanPersistence:
    def test_roundtrip(self, tmp_path):
        d = tmp_path / "state"
        d.mkdir()
        pm = PhaseManager(d)
        plan = pm.load_plan()
        plan.current_phase = "P1"
        pm._plan = plan
        pm.save_plan()

        # Reload
        pm2 = PhaseManager(d)
        plan2 = pm2.load_plan()
        assert plan2.current_phase == "P1"
