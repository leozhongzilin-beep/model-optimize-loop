"""ROLLBACK executor 测试 (grill-me Feature 1: 确定性回滚)。"""

import subprocess
from pathlib import Path

import pytest

from orchestration.registry import Registry
from orchestration.rollback import RollbackExecutor
from orchestration.schema import ExperimentRecord
from orchestration.state_manager import StateManager


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.strip()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """带一个 baseline commit 的临时 git 仓库（config.yaml 被跟踪）。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "config.yaml").write_text("lr: 0.001\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "baseline")
    return repo


def executor(git_repo: Path) -> RollbackExecutor:
    return RollbackExecutor(framework_root=git_repo, domain_repo_root=git_repo)


class TestInplaceRollback:
    def test_reverts_uncommitted_working_tree(self, git_repo):
        # 配置级 in-place：改动未提交 → git checkout 恢复
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        report = executor(git_repo).execute(
            experiment_id="EXP-0042", reason="primary_regressed", mode="inplace",
            changed_files=["config.yaml"],
        )
        assert report["status"] == "ROLLED_BACK"
        assert report["action"] == "inplace_checkout"
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.001\n"

    def test_noop_when_no_changed_files(self, git_repo):
        report = executor(git_repo).execute(
            experiment_id="EXP-0042", reason="x", mode="inplace", changed_files=[],
        )
        assert report["action"] == "noop"
        assert report["status"] == "ROLLED_BACK"


class TestWorktreeRollback:
    def test_resets_experiment_commit(self, git_repo):
        # 代码级 worktree：实验 commit → reset --hard 回父 commit
        (git_repo / "config.yaml").write_text("lr: 0.02\n", encoding="utf-8")
        git(git_repo, "add", ".")
        git(git_repo, "commit", "-q", "-m", "experiment")
        parent = git(git_repo, "rev-parse", "HEAD~1")
        report = executor(git_repo).execute(
            experiment_id="EXP-0042", reason="regression", mode="worktree",
            worktree_path=git_repo, parent_commit=parent,
        )
        assert report["status"] == "ROLLED_BACK"
        assert report["action"] == "worktree_reset"
        assert (git_repo / "config.yaml").read_text(encoding="utf-8") == "lr: 0.001\n"

    def test_worktree_requires_parent_commit(self, git_repo):
        with pytest.raises(ValueError):
            executor(git_repo).execute(
                experiment_id="EXP-0042", reason="x", mode="worktree", worktree_path=git_repo,
            )


class TestBookkeeping:
    def test_registry_and_state_machine(self, tmp_path, git_repo):
        reg = Registry(tmp_path / "registry")
        sm = StateManager(tmp_path / "state")
        reg.insert_experiment(ExperimentRecord(
            experiment_id="EXP-0042", goal_id="GOAL-ILT-001", type="LOSS_CHANGE", status="COMPLETED",
        ))
        (git_repo / "config.yaml").write_text("lr: 0.01\n", encoding="utf-8")
        executor(git_repo).execute(
            experiment_id="EXP-0042", reason="primary_regressed", mode="inplace",
            changed_files=["config.yaml"], registry=reg, state_manager=sm, from_state="RUN_EVALUATION",
        )
        # registry: 状态 → ROLLED_BACK，决策 → ROLLBACK
        assert reg.get_experiment("EXP-0042")["status"] == "ROLLED_BACK"
        assert reg.decision_history("EXP-0042")[-1]["decision"] == "ROLLBACK"
        # 状态机: RUN_EVALUATION → ROLLBACK → IDLE
        assert sm.restore()["state"] == "IDLE"
        assert sm.restore()["previous_state"] == "ROLLBACK"
