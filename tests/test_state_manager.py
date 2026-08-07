"""M7 state_manager 测试 (PRD §6 M7)。"""

import pytest

from orchestration.state_manager import StateManager


def test_valid_transition_updates_active_run(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": "EXP-0042"})
    run = sm.restore()
    assert run["state"] == "LOAD_CONTEXT"
    assert run["previous_state"] == "IDLE"
    assert run["experiment_id"] == "EXP-0042"


def test_invalid_transition_rejected(tmp_path):
    sm = StateManager(tmp_path)
    with pytest.raises(ValueError):
        sm.transition("IDLE", "RUN_TRAINING")


def test_restore_none_when_no_active_run(tmp_path):
    sm = StateManager(tmp_path)
    assert sm.restore() is None


def test_loop_progression(tmp_path):
    sm = StateManager(tmp_path)
    path = [
        ("IDLE", "LOAD_CONTEXT"),
        ("LOAD_CONTEXT", "VALIDATE_GOAL"),
        ("VALIDATE_GOAL", "SELECT_BASELINE"),
        ("SELECT_BASELINE", "FORM_HYPOTHESIS"),
        ("FORM_HYPOTHESIS", "CREATE_PLAN"),
        ("CREATE_PLAN", "CREATE_WORKSPACE"),
        ("CREATE_WORKSPACE", "APPLY_CHANGES"),
        ("APPLY_CHANGES", "PREFLIGHT_REVIEW"),
        ("PREFLIGHT_REVIEW", "RUN_TRAINING"),
        ("RUN_TRAINING", "RUN_EVALUATION"),
        ("RUN_EVALUATION", "ANALYZE_RESULTS"),
        ("ANALYZE_RESULTS", "POST_RUN_REVIEW"),
        ("POST_RUN_REVIEW", "DECIDE"),
        ("DECIDE", "WRITE_MEMORY"),
        ("WRITE_MEMORY", "UPDATE_STATE"),
        ("UPDATE_STATE", "NEXT_LOOP"),
    ]
    for f, t in path:
        sm.transition(f, t)
    assert sm.restore()["state"] == "NEXT_LOOP"


def test_preflight_reject_revise_plan(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("PREFLIGHT_REVIEW", "CREATE_PLAN")  # 修订计划
    assert sm.restore()["state"] == "CREATE_PLAN"
    sm.transition("CREATE_PLAN", "CREATE_WORKSPACE")
    assert sm.restore()["state"] == "CREATE_WORKSPACE"


# ---- COMMIT_CHANGE 状态（Spec §10.2 worktree 实验：Preflight → Commit → Train）----


def test_commit_change_state_valid_and_walks_to_training(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("PREFLIGHT_REVIEW", "COMMIT_CHANGE")
    assert sm.restore()["state"] == "COMMIT_CHANGE"
    sm.transition("COMMIT_CHANGE", "RUN_TRAINING")
    assert sm.restore()["state"] == "RUN_TRAINING"


def test_commit_change_can_rollback(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("PREFLIGHT_REVIEW", "COMMIT_CHANGE")
    sm.transition("COMMIT_CHANGE", "ROLLBACK")
    assert sm.restore()["state"] == "ROLLBACK"


def test_invalid_transition_to_commit_change_rejected(tmp_path):
    sm = StateManager(tmp_path)
    with pytest.raises(ValueError):
        sm.transition("RUN_TRAINING", "COMMIT_CHANGE")  # 只能从 PREFLIGHT_REVIEW 进入


def test_transition_persists_worktree_metadata(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition(
        "CREATE_WORKSPACE", "APPLY_CHANGES",
        {
            "experiment_id": "EXP-0042",
            "workspace": "C:/ws/workspaces/EXP-0042",
            "branch": "exp/EXP-0042",
            "parent_commit": "abc123",
            "worktree_path": "C:/ws/workspaces/EXP-0042",
        },
    )
    run = sm.restore()
    assert run["parent_commit"] == "abc123"
    assert run["worktree_path"] == "C:/ws/workspaces/EXP-0042"
    assert run["workspace"] == "C:/ws/workspaces/EXP-0042"
    assert run["branch"] == "exp/EXP-0042"


def test_transition_worktree_metadata_defaults_none(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": "EXP-0042"})
    run = sm.restore()
    assert run["parent_commit"] is None
    assert run["worktree_path"] is None


def test_rollback_to_idle(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("RUN_TRAINING", "ROLLBACK")
    sm.transition("ROLLBACK", "IDLE")
    assert sm.restore()["state"] == "IDLE"


def test_save_and_load_state_roundtrip(tmp_path):
    sm = StateManager(tmp_path)
    from orchestration.schema import BestRun, ResearchState

    state = ResearchState(
        goal_id="GOAL-ILT-001",
        best_run=BestRun(experiment_id="EXP-0042", metrics={"EPE": 5.1}),
        iterations_used=3,
        gpu_hours_used=4.5,
    )
    sm.save_state(state)
    loaded = sm.load_state()
    assert loaded.goal_id == "GOAL-ILT-001"
    assert loaded.best_run.experiment_id == "EXP-0042"
    assert loaded.iterations_used == 3
    assert loaded.gpu_hours_used == 4.5


def test_blacklist_add_remove_match(tmp_path):
    sm = StateManager(tmp_path)
    # 初始空
    assert sm.load_state().blacklist == []
    # 添加
    sm.add_blacklist("corner-aware loss")
    assert sm.load_state().blacklist == ["corner-aware loss"]
    # 关键词匹配（planner 拦截用）
    assert sm.blacklist_matches("尝试 corner-aware loss 的变体") == ["corner-aware loss"]
    assert sm.blacklist_matches("换优化器") == []
    # 去重 + 删除
    sm.add_blacklist("corner-aware loss")
    assert len(sm.load_state().blacklist) == 1
    sm.remove_blacklist("corner-aware loss")
    assert sm.load_state().blacklist == []


def _goal():
    from orchestration.schema import ResearchGoal
    return ResearchGoal(
        goal_id="GOAL-ILT-001",
        title="ILT mask optimization",
        primary_metric={"name": "EPE", "direction": "minimize", "target": None, "min_improvement": 0.02},
    )


def _decision(exp_id, decision):
    from orchestration.schema import Decision
    return Decision(experiment_id=exp_id, decision=decision, reason="r", evidence=["e"])


def test_apply_decision_keep_as_best_updates_state(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    d = _decision("EXP-0001", "KEEP_AS_BEST")
    state = sm.apply_decision(d, {"EPE": 9.8, "L2": 10000.0, "PVB": 200.0}, _goal(),
                              duration_s=0.5, single_seed=True)
    assert state.iterations_used == 1
    assert state.no_improvement_rounds == 0
    assert state.best_run.experiment_id == "EXP-0001"
    assert state.best_run.metrics["EPE"] == 9.8
    assert state.best_run.single_seed is True
    assert state.gpu_hours_used == pytest.approx(0.5 / 3600)
    assert state.current_experiment_id == "EXP-0001"
    assert state.last_decision["decision"] == "KEEP_AS_BEST"


def test_apply_decision_reject_increments_no_improvement(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    d = _decision("EXP-0002", "REJECT")
    state = sm.apply_decision(d, {"EPE": 9.9, "L2": 10000.0, "PVB": 200.0}, _goal())
    assert state.iterations_used == 1
    assert state.no_improvement_rounds == 1
    assert state.best_run is None
    state = sm.apply_decision(d, {"EPE": 10.0, "L2": 10000.0, "PVB": 200.0}, _goal())
    assert state.no_improvement_rounds == 2


def test_apply_decision_rollback_increments_and_no_best(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    d = _decision("EXP-0003", "ROLLBACK")
    state = sm.apply_decision(d, {"EPE": 11.0, "L2": 10000.0, "PVB": 200.0}, _goal())
    assert state.iterations_used == 1
    assert state.no_improvement_rounds == 1
    assert state.best_run is None


def test_apply_decision_keep_resets_no_improvement(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    sm.apply_decision(_decision("EXP-0004", "REJECT"), {"EPE": 10.0, "L2": 1.0, "PVB": 1.0}, _goal())
    state = sm.apply_decision(_decision("EXP-0005", "KEEP_AS_BEST"), {"EPE": 9.0, "L2": 1.0, "PVB": 1.0}, _goal())
    assert state.no_improvement_rounds == 0
    assert state.best_run.experiment_id == "EXP-0005"


def test_apply_decision_filters_non_scalar_metrics(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    d = _decision("EXP-0006", "KEEP_AS_BEST")
    state = sm.apply_decision(d, {"EPE": 9.8, "per_testcase": [{"EPE": 9.8}], "finetuned": None}, _goal())
    assert "per_testcase" not in state.best_run.metrics
    assert "finetuned" not in state.best_run.metrics
    assert state.best_run.metrics["EPE"] == 9.8


def test_apply_decision_goal_mismatch_rejected(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-OTHER"))
    with pytest.raises(ValueError):
        sm.apply_decision(_decision("EXP-0007", "KEEP_AS_BEST"), {"EPE": 9.8}, _goal())
