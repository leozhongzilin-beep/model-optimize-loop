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


# --------------------------------------------------------------------------- #
# M3 归因预算（Q10/Q11）：ResearchState.root_direction + attribution_rounds
# REVISE +1、耗尽归零、按方向独立、对策有效归零
# --------------------------------------------------------------------------- #


def _revision_decision(exp_id, root_direction="overfitting_revision"):
    from orchestration.schema import Decision
    return Decision(
        experiment_id=exp_id,
        decision="ROLLBACK",
        reason="primary_regressed_rollback",
        evidence=["e"],
        next_experiment={
            "type": "REVISION_PACKAGE",
            "is_revision": True,
            "exploratory": True,
            "root_direction": root_direction,
            "failure_mode": "OVERFITTING",
            "attribution_round": 1,
            "max_attribution_rounds": 3,
            "focus": "single_primary_hypothesis",
        },
    )


def _exhausted_reject_decision(exp_id):
    from orchestration.schema import Decision
    return Decision(
        experiment_id=exp_id,
        decision="REJECT",
        reason="attribution_budget_exhausted_discard",
        evidence=["attribution_rounds=3 >= max=3", "failure_mode=OVERFITTING"],
    )


def _apply(sm, decision, result=None):
    return sm.apply_decision(decision, result or {"EPE": 10.0}, _goal())


def test_apply_decision_research_state_attribution_defaults(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    state = sm.load_state()
    assert state.attribution_rounds == 0
    assert state.root_direction is None


def test_apply_revision_package_increments_attribution_rounds(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    state = _apply(sm, _revision_decision("EXP-0001"))
    assert state.attribution_rounds == 1
    assert state.root_direction == "overfitting_revision"


def test_apply_revision_same_direction_increments(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    _apply(sm, _revision_decision("EXP-0001"))
    state = _apply(sm, _revision_decision("EXP-0002", "overfitting_revision"))
    assert state.attribution_rounds == 2  # 同一方向累计
    assert state.root_direction == "overfitting_revision"


def test_apply_revision_different_direction_resets_budget(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    _apply(sm, _revision_decision("EXP-0001", "overfitting_revision"))
    _apply(sm, _revision_decision("EXP-0002", "overfitting_revision"))
    # 按方向独立：换方向 → 预算从 0 起
    state = _apply(sm, _revision_decision("EXP-0003", "pattern_revision"))
    assert state.attribution_rounds == 1
    assert state.root_direction == "pattern_revision"


def test_apply_budget_exhausted_reject_resets(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    _apply(sm, _revision_decision("EXP-0001"))
    _apply(sm, _revision_decision("EXP-0002", "overfitting_revision"))
    state = _apply(sm, _exhausted_reject_decision("EXP-0003"))
    assert state.attribution_rounds == 0  # 耗尽归零
    assert state.root_direction is None  # 方向舍弃


def _q20_keep_decision(exp_id):
    from orchestration.schema import Decision
    return Decision(
        experiment_id=exp_id,
        decision="KEEP_AS_BEST",
        reason="revision_secondary_improved_within_noise_band",
        evidence=["is_revision=True", "任一副指标改善"],
    )


def test_apply_revision_success_keep_as_best_resets_attribution(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    _apply(sm, _revision_decision("EXP-0001"))
    # 对策有效（Q20 晋级 KEEP_AS_BEST）→ 归因预算归零，方向收敛
    state = _apply(sm, _q20_keep_decision("EXP-0002"))
    assert state.attribution_rounds == 0
    assert state.root_direction is None


def test_apply_non_revision_keep_as_best_preserves_attribution(tmp_path):
    # MEDIUM-3：非 revision 的 KEEP_AS_BEST 不得归零在途归因方向（预算按方向独立，不被无关晋级打断）
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    _apply(sm, _revision_decision("EXP-0001"))
    state = _apply(sm, _decision("EXP-0002", "KEEP_AS_BEST"))  # 普通 KEEP（reason="r"）
    assert state.attribution_rounds == 1  # 归因方向仍在，不归零
    assert state.root_direction == "overfitting_revision"


def test_attribution_rounds_loop_to_exhaustion(tmp_path):
    """M3 集成：3 轮 revision 经 evaluate+apply_decision 走到底，第 4 次退化 → REJECT 舍弃（MEDIUM-5）。"""
    from orchestration.decision_engine import evaluate
    from orchestration.schema import Diagnosis, Finding, ResearchState

    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    goal = _goal()
    baseline = {"EPE": 5.6}

    def diag() -> Diagnosis:
        return Diagnosis(
            experiment_id="EXP-x", summary="x", failure_mode="OVERFITTING",
            findings=[Finding(type="NEGATIVE", claim="x", evidence=[], confidence=0.8)],
        )

    for round_no in range(1, 4):
        state = sm.load_state()
        d = evaluate(result={"EPE": 6.0}, baseline=baseline, goal=goal,
                     experiment_id=f"EXP-{round_no}", diagnosis=diag(),
                     attribution_rounds=state.attribution_rounds, max_attribution_rounds=3)
        assert d.decision == "ROLLBACK"
        assert d.next_experiment["type"] == "REVISION_PACKAGE"
        state = sm.apply_decision(d, {"EPE": 6.0}, goal)
        assert state.attribution_rounds == round_no
    # 第 4 次：预算耗尽 → REJECT 舍弃 + 归零
    state = sm.load_state()
    assert state.attribution_rounds == 3
    d = evaluate(result={"EPE": 6.0}, baseline=baseline, goal=goal,
                 experiment_id="EXP-4", diagnosis=diag(),
                 attribution_rounds=state.attribution_rounds, max_attribution_rounds=3)
    assert d.decision == "REJECT"
    assert "attribution_budget_exhausted" in d.reason
    state = sm.apply_decision(d, {"EPE": 6.0}, goal)
    assert state.attribution_rounds == 0
    assert state.root_direction is None


# --------------------------------------------------------------------------- #
# M5: next_experiment 透传进 active_run.json（REVISION_PACKAGE 生命周期）
# PRD §4: dispatch_rollback → next_experiment 透传 → 下一轮 FORM_HYPOTHESIS 读取
# --------------------------------------------------------------------------- #


def test_persist_and_read_next_experiment_roundtrip(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": "EXP-0001"})
    nx = {
        "type": "REVISION_PACKAGE",
        "is_revision": True,
        "exploratory": True,
        "root_direction": "overfitting_revision",
        "failure_mode": "OVERFITTING",
        "attribution_round": 1,
        "max_attribution_rounds": 3,
        "focus": "single_primary_hypothesis",
    }
    sm.persist_next_experiment(nx)
    assert sm.read_next_experiment() == nx


def test_read_next_experiment_none_when_absent(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": "EXP-0001"})
    assert sm.read_next_experiment() is None


def test_read_next_experiment_none_when_no_active_run(tmp_path):
    sm = StateManager(tmp_path)
    assert sm.read_next_experiment() is None


def test_persist_next_experiment_preserves_state_machine(tmp_path):
    # 透传不能破坏状态机位置（active_run 仍记录当前 state）
    sm = StateManager(tmp_path)
    sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": "EXP-0001"})
    sm.transition("LOAD_CONTEXT", "VALIDATE_GOAL", {"experiment_id": "EXP-0001"})
    sm.persist_next_experiment({"type": "REVISION_PACKAGE", "root_direction": "x"})
    assert sm.restore()["state"] == "VALIDATE_GOAL"  # 状态不因透传改变
    assert sm.read_next_experiment()["root_direction"] == "x"


def test_persist_next_experiment_overwrites_previous(tmp_path):
    sm = StateManager(tmp_path)
    sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": "EXP-0001"})
    sm.persist_next_experiment({"root_direction": "a"})
    sm.persist_next_experiment({"root_direction": "b"})
    assert sm.read_next_experiment()["root_direction"] == "b"


def test_persist_next_experiment_is_atomic(tmp_path, monkeypatch):
    """M3（code-review）：active_run.json 是 watchdog 并发 actor 共享文件，
    persist 必须经 write_text_atomic（临时文件 + os.replace）原子写——写一半崩溃不截断既有内容。

    RED：打桩 write_text_atomic 立即抛（不碰盘）。旧实现（write_json）根本不调用它 → 不抛，
    pytest.raises 失败；修复后（走 write_text_atomic）→ 抛异常且旧内容完整保留。
    """
    import json

    from orchestration import state_manager as sm_mod

    sm = StateManager(tmp_path)
    sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": "EXP-0001"})

    def _boom(path, text):
        raise RuntimeError("crash before replace")

    monkeypatch.setattr(sm_mod, "write_text_atomic", _boom)
    with pytest.raises(RuntimeError):
        sm.persist_next_experiment({"root_direction": "x"})
    # 原子写路径：崩溃发生在 os.replace 之前，旧 active_run 内容完整保留
    data = json.loads(sm.active_run_file.read_text(encoding="utf-8"))
    assert data["state"] == "LOAD_CONTEXT"
    assert data["experiment_id"] == "EXP-0001"
