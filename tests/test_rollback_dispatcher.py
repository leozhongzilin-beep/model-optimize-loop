"""RollbackDispatcher 调度层测试 (Milestone 1: rollback-dispatch-autonomous-loop)。

对齐 plan Tasks 1-3：
- `_resolve_from_state`：active_run state 合法 → 用之；非法 → 回退 previous_state；
  均非法 / 无 active_run → fail-loud。
- `dispatch_rollback`：worktree 调度 + 物理 teardown；inplace 三方一致（registry/git/state）；
  inplace 缺 changed_files 报错；已 ROLLED_BACK 幂等守卫返回 NOOP。
- `revert_inplace_reject`：in-place REJECT 还原 config、REJECT 决策保留、实验状态不变；
  非 git 域显式 SKIPPED；无 changed_files NOOP。
"""

import subprocess
from pathlib import Path

import pytest

from orchestration.registry import Registry
from orchestration.rollback_dispatcher import RollbackDispatcher
from orchestration.schema import ExperimentRecord
from orchestration.state_manager import StateManager
from orchestration.worktree import WorktreeManager


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.strip()


def git_optional(cwd: Path, *args: str) -> str | None:
    try:
        return git(cwd, *args)
    except subprocess.CalledProcessError:
        return None


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """带 baseline commit 的临时 git 仓库（config.yaml 被跟踪）。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "config.yaml").write_text("lr: 0.001\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "baseline")
    return repo


@pytest.fixture
def framework(tmp_path: Path) -> Path:
    """tmp 框架根（registry/state 由调度层惰性创建）。"""
    return tmp_path / "framework"


@pytest.fixture
def sm(framework: Path) -> StateManager:
    return StateManager(framework / "state")


def _register(git_repo: Path, framework: Path, exp_id: str = "EXP-0042") -> Registry:
    reg = Registry(framework / "registry")
    reg.insert_experiment(ExperimentRecord(
        experiment_id=exp_id, goal_id="GOAL-ILT-001", type="LOSS_CHANGE", status="COMPLETED",
    ))
    return reg


def _dispatcher(framework: Path, git_repo: Path) -> RollbackDispatcher:
    return RollbackDispatcher(framework, domain_repo_root=git_repo)


def _at_run_evaluation(sm: StateManager, exp_id: str = "EXP-0042") -> None:
    """把 active_run 推到 RUN_EVALUATION（ROLLBACK 合法源状态）。"""
    sm.transition("RUN_TRAINING", "RUN_EVALUATION", {"experiment_id": exp_id})


class TestFromStateInference:
    def test_uses_state_when_rollback_reachable(self, framework, git_repo, sm):
        _at_run_evaluation(sm)
        assert _dispatcher(framework, git_repo)._resolve_from_state(sm) == "RUN_EVALUATION"

    def test_uses_post_run_review_state(self, framework, git_repo, sm):
        sm.transition("ANALYZE_RESULTS", "POST_RUN_REVIEW", {"experiment_id": "EXP-0042"})
        assert _dispatcher(framework, git_repo)._resolve_from_state(sm) == "POST_RUN_REVIEW"

    def test_falls_back_to_previous_state(self, framework, git_repo, sm):
        # state=DECIDE 非合法源 → 回退 previous_state=POST_RUN_REVIEW
        sm.transition("POST_RUN_REVIEW", "DECIDE", {"experiment_id": "EXP-0042"})
        assert _dispatcher(framework, git_repo)._resolve_from_state(sm) == "POST_RUN_REVIEW"

    def test_state_and_previous_illegal_raises(self, framework, git_repo, sm):
        # state=WRITE_MEMORY / previous=DECIDE 均非合法源 → fail-loud
        sm.transition("DECIDE", "WRITE_MEMORY", {"experiment_id": "EXP-0042"})
        with pytest.raises(RuntimeError):
            _dispatcher(framework, git_repo)._resolve_from_state(sm)

    def test_no_active_run_raises(self, framework, git_repo, sm):
        with pytest.raises(RuntimeError):
            _dispatcher(framework, git_repo)._resolve_from_state(sm)


class TestDispatchInplace:
    def test_inplace_rollback_three_way_consistency(self, framework, git_repo, sm):
        _register(git_repo, framework)
        _at_run_evaluation(sm)
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        reg = Registry(framework / "registry")

        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="primary_regressed", source="decision_engine",
            changed_files=["config.yaml"], registry=reg, state_manager=sm,
        )
        assert rpt["status"] == "ROLLED_BACK"
        assert rpt["mode"] == "inplace"
        assert rpt["source"] == "decision_engine"
        assert rpt["from_state"] == "RUN_EVALUATION"
        # 三方一致：git 还原 + registry ROLLED_BACK/ROLLBACK 决策 + 状态机 IDLE
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.001\n"
        assert reg.get_experiment("EXP-0042")["status"] == "ROLLED_BACK"
        assert reg.decision_history("EXP-0042")[-1]["decision"] == "ROLLBACK"
        assert sm.restore()["state"] == "IDLE"

    def test_inplace_requires_changed_files(self, framework, git_repo, sm):
        _register(git_repo, framework)
        _at_run_evaluation(sm)
        with pytest.raises(ValueError):
            _dispatcher(framework, git_repo).dispatch_rollback(
                experiment_id="EXP-0042", reason="x", source="decision_engine",
                changed_files=None, registry=Registry(framework / "registry"), state_manager=sm,
            )

    def test_already_rolled_back_returns_noop(self, framework, git_repo, sm):
        reg = _register(git_repo, framework)
        reg.update_status("EXP-0042", "ROLLED_BACK")
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="x", source="reviewer",
            changed_files=["config.yaml"], registry=reg, state_manager=sm,
        )
        assert rpt["status"] == "NOOP"
        assert rpt["mode"] == "noop"
        # NOOP 不再触碰工作树
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.01\n"


class TestDispatchNextExperiment:
    def test_rollback_persists_next_experiment_to_active_run(self, framework, git_repo, sm):
        """M5：REVISION_PACKAGE 生命周期 —— dispatch_rollback 后 next_experiment 透传进 active_run.json。

        PRD §4：decision_engine 返回 ROLLBACK + next_experiment{type:REVISION_PACKAGE,...}
        → dispatch_rollback（撤销+记账+状态机收尾）→ next_experiment 透传 → 下一轮 FORM_HYPOTHESIS 读取。
        """
        _register(git_repo, framework)
        _at_run_evaluation(sm)
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        reg = Registry(framework / "registry")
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
        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="primary_regressed_rollback", source="decision_engine",
            changed_files=["config.yaml"], next_experiment=nx,
            registry=reg, state_manager=sm,
        )
        assert rpt["status"] == "ROLLED_BACK"
        # 状态机收尾到 IDLE 后，next_experiment 透传进 active_run.json（下一轮 FORM_HYPOTHESIS 读取）
        assert sm.restore()["state"] == "IDLE"
        assert sm.read_next_experiment() == nx

    def test_rollback_without_next_experiment_keeps_absent(self, framework, git_repo, sm):
        """M5：普通 ROLLBACK（无 revision 包）不透传 next_experiment —— active_run 不出现该字段。"""
        _register(git_repo, framework)
        _at_run_evaluation(sm)
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        reg = Registry(framework / "registry")
        _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="primary_regressed", source="decision_engine",
            changed_files=["config.yaml"], registry=reg, state_manager=sm,
        )
        assert sm.read_next_experiment() is None

    def test_noop_rolled_back_persists_next_experiment(self, framework, git_repo, sm):
        """M1（code-review）：幂等守卫 NOOP（已 ROLLED_BACK）时 next_experiment 仍须透传。

        双触发源并发（reviewer/watchdog 先回滚，decision_engine 后到）是幂等守卫存在的场景；
        若 NOOP 分支不透传，REVISION_PACKAGE 指令在该场景被静默丢弃（dead branch 修复）。
        ROLLBACK_EXHAUSTED 方向已终结，不透传（不得复活已舍弃方向）。
        """
        reg = _register(git_repo, framework)
        reg.update_status("EXP-0042", "ROLLED_BACK")  # 幂等守卫：已回滚 → NOOP
        _at_run_evaluation(sm)
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        nx = {"type": "REVISION_PACKAGE", "is_revision": True, "root_direction": "overfitting_revision"}
        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="primary_regressed_rollback", source="decision_engine",
            changed_files=["config.yaml"], next_experiment=nx,
            registry=reg, state_manager=sm,
        )
        assert rpt["status"] == "NOOP"
        assert sm.read_next_experiment() == nx  # NOOP 不透传则此处 None → RED

    def test_noop_exhausted_does_not_resurrect_direction(self, framework, git_repo, sm):
        """M1（code-review）：ROLLBACK_EXHAUSTED（方向已终结转人工）→ 不透传，不得复活。"""
        reg = _register(git_repo, framework)
        reg.update_status("EXP-0042", "ROLLBACK_EXHAUSTED")
        _at_run_evaluation(sm)
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        nx = {"type": "REVISION_PACKAGE", "is_revision": True, "root_direction": "x"}
        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="r", source="reviewer",
            changed_files=["config.yaml"], next_experiment=nx,
            registry=reg, state_manager=sm,
        )
        assert rpt["status"] == "NOOP"
        assert sm.read_next_experiment() is None


class TestDispatchWorktree:
    def test_worktree_rollback_resets_and_tears_down(self, framework, git_repo, sm):
        wtm = WorktreeManager(framework, domain_repo_root=git_repo)
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        # 模拟实验改动并提交（worktree 内，discard 目标 = parent_commit）
        (wt / "config.yaml").write_text("lr: 0.02\n", encoding="utf-8")
        git(wt, "add", "config.yaml")
        git(wt, "commit", "-q", "-m", "experiment")
        _register(git_repo, framework)
        _at_run_evaluation(sm)
        reg = Registry(framework / "registry")

        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="regression", source="decision_engine",
            changed_files=["config.yaml"], registry=reg, state_manager=sm, worktree_manager=wtm,
        )
        assert rpt["status"] == "ROLLED_BACK"
        assert rpt["mode"] == "worktree"
        assert rpt["from_state"] == "RUN_EVALUATION"
        # 物理 teardown：worktree 目录已删 + 分支已删 + 元数据已清
        assert not wt.exists()
        assert git_optional(git_repo, "rev-parse", "--verify", "refs/heads/exp/EXP-0042") is None
        assert wtm.meta("EXP-0042") == {}
        # main 未被触碰
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.001\n"
        # 三方一致
        assert reg.get_experiment("EXP-0042")["status"] == "ROLLED_BACK"
        assert sm.restore()["state"] == "IDLE"


class TestRejectInplace:
    def test_inplace_reject_reverts_config_keeps_decision(self, framework, git_repo):
        reg = _register(git_repo, framework)
        reg.insert_decision("EXP-0042", "REJECT", reason="no_improvement_or_trade")
        (git_repo / "config.yaml").write_text("lr: 0.02\n", encoding="utf-8")

        rpt = _dispatcher(framework, git_repo).revert_inplace_reject(
            experiment_id="EXP-0042", reason="no_improvement_or_trade",
            changed_files=["config.yaml"], registry=reg,
        )
        assert rpt["status"] == "REVERTED"
        assert rpt["mode"] == "inplace"
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.001\n"
        # REJECT 决策保留（不被 ROLLBACK 覆盖）；实验状态不变
        assert reg.decision_history("EXP-0042")[-1]["decision"] == "REJECT"
        assert reg.get_experiment("EXP-0042")["status"] == "COMPLETED"

    def test_reject_no_changed_files_returns_noop(self, framework, git_repo):
        rpt = _dispatcher(framework, git_repo).revert_inplace_reject(
            experiment_id="EXP-0042", reason="x", changed_files=[],
        )
        assert rpt["status"] == "NOOP"

    def test_reject_non_git_domain_skipped_explicitly(self, framework, tmp_path):
        # 非 git 域无可还原 baseline → 显式 SKIPPED（不假装回滚成功）
        plain = tmp_path / "plain_domain"
        plain.mkdir()
        (plain / "config.yaml").write_text("lr: 0.02\n", encoding="utf-8")
        rpt = _dispatcher(framework, plain).revert_inplace_reject(
            experiment_id="EXP-0042", reason="x", changed_files=["config.yaml"],
        )
        assert rpt["status"] == "SKIPPED"
        assert rpt["action"] == "no_git_baseline"
        assert (plain / "config.yaml").read_text(encoding="utf-8") == "lr: 0.02\n"


class TestRetryAndExhaustion:
    """Milestone 2 MVP 2: 回滚失败自动重试 N 次（默认 3），耗尽 → ROLLBACK_EXHAUSTED 转人工。

    - 瞬态失败重试成功：attempts == max_retries（实际执行次数），三方一致。
    - 永久失败耗尽：registry 状态 ROLLBACK_EXHAUSTED + 审计事件 + recovery_action 转人工。
    - 已耗尽幂等 NOOP（防 watchdog 每 30min 重复触发）。
    """

    def test_retry_succeeds_after_transient_failure(self, framework, git_repo, sm, monkeypatch):
        _register(git_repo, framework)
        _at_run_evaluation(sm)
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        reg = Registry(framework / "registry")

        from orchestration.rollback import RollbackExecutor

        real_git = RollbackExecutor._git
        calls = {"n": 0}

        def flaky_git(self, cwd, *args):
            # 前 2 次 checkout 瞬态失败 → 第 3 次（最后一次尝试）成功
            if "checkout" in args and calls["n"] < 2:
                calls["n"] += 1
                raise subprocess.CalledProcessError(1, ["git", *args])
            return real_git(self, cwd, *args)

        monkeypatch.setattr(RollbackExecutor, "_git", flaky_git)

        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="primary_regressed", source="decision_engine",
            changed_files=["config.yaml"], registry=reg, state_manager=sm,
            max_retries=3, retry_delay_s=0.0,
        )
        assert rpt["status"] == "ROLLED_BACK"
        assert rpt["attempts"] == 3
        assert rpt["max_retries"] == 3
        assert rpt["mode"] == "inplace"
        # 三方一致：git 已还原 + registry ROLLED_BACK + 状态机 IDLE
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.001\n"
        assert reg.get_experiment("EXP-0042")["status"] == "ROLLED_BACK"
        assert reg.decision_history("EXP-0042")[-1]["decision"] == "ROLLBACK"
        assert sm.restore()["state"] == "IDLE"

    def test_rollback_exhausted_after_max_retries(self, framework, git_repo, sm):
        _register(git_repo, framework)
        _at_run_evaluation(sm)
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        reg = Registry(framework / "registry")

        # ghost.py 未跟踪 → git checkout 永久失败（pathspec 不匹配，且不部分还原 config.yaml）
        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="primary_regressed", source="decision_engine",
            changed_files=["config.yaml", "ghost.py"], registry=reg, state_manager=sm,
            max_retries=3, retry_delay_s=0.0,
        )
        assert rpt["status"] == "ROLLBACK_EXHAUSTED"
        assert rpt["attempts"] == 3
        assert rpt["max_retries"] == 3
        assert rpt["mode"] == "inplace"
        # registry 状态升级 ROLLBACK_EXHAUSTED + 审计事件 + recovery_action 转人工信号
        assert reg.get_experiment("EXP-0042")["status"] == "ROLLBACK_EXHAUSTED"
        assert sm.restore()["recovery_action"] == "ROLLBACK_EXHAUSTED"
        assert sm.restore()["state"] == "IDLE"
        events = (framework / "registry" / "events.jsonl").read_text(encoding="utf-8")
        assert "rollback_exhausted" in events
        # git 还原失败：config.yaml 保持改动（未部分还原）
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.01\n"

    def test_already_exhausted_returns_noop(self, framework, git_repo, sm):
        reg = _register(git_repo, framework)
        reg.update_status("EXP-0042", "ROLLBACK_EXHAUSTED")
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        rpt = _dispatcher(framework, git_repo).dispatch_rollback(
            experiment_id="EXP-0042", reason="x", source="watchdog",
            changed_files=["config.yaml"], registry=reg, state_manager=sm,
        )
        assert rpt["status"] == "NOOP"
        assert rpt["action"] == "already_exhausted"
        assert rpt["mode"] == "noop"
        # NOOP 不再触碰工作树
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.01\n"
