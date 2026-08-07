"""WorktreeManager 测试：逐实验 git 提交 + worktree 隔离 (Spec §10.1-10.3)。"""

import subprocess
from pathlib import Path

import pytest

from orchestration.schema import ExperimentPlan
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
def wtm(git_tmp_domain: Path, tmp_framework: Path) -> WorktreeManager:
    return WorktreeManager(tmp_framework, domain_repo_root=git_tmp_domain)


def _plan(exp_id: str = "EXP-0042") -> ExperimentPlan:
    return ExperimentPlan(
        experiment_id=exp_id, parent_run_id="EXP-0038", goal_id="GOAL-ILT-001",
        type="LOSS_CHANGE", risk_level="L2",
        changes={"loss.weight": 0.1}, changed_files=["dev/KAUNetILT.py"],
        hypothesis="Boundary weighting improves local contour accuracy",
    )


class TestCreate:
    def test_create_creates_branch_and_worktree(self, wtm, git_tmp_domain):
        meta = wtm.create("EXP-0042")
        assert meta["branch"] == "exp/EXP-0042"
        wt = Path(meta["worktree_path"])
        assert wt.exists()
        # branch 存在 + worktree HEAD 在其上
        assert git_optional(git_tmp_domain, "rev-parse", "--verify", "refs/heads/exp/EXP-0042") is not None
        assert git(wt, "branch", "--show-current") == "exp/EXP-0042"
        # parent_commit == base_commit == baseline sha
        base = git(git_tmp_domain, "rev-parse", "HEAD")
        assert meta["parent_commit"] == base
        assert meta["base_commit"] == base
        # worktree 已注册
        assert any("EXP-0042" in w["worktree_path"] for w in wtm.list())
        # worktree 树干净（从 commit 物化）
        assert git(wt, "status", "--porcelain") == ""

    def test_create_ignores_dirty_main(self, wtm, git_tmp_domain):
        # 主工作树 dirty：已跟踪文件改动 + 未跟踪新文件
        (git_tmp_domain / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# dirty main\n", encoding="utf-8")
        (git_tmp_domain / "dev" / "bench_bs.py").write_text("x=1\n", encoding="utf-8")
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        # 实验 worktree 完全干净：dirty/untracked 文件不进 worktree
        assert git(wt, "status", "--porcelain") == ""
        assert not (wt / "dev" / "bench_bs.py").exists()
        # 主工作树保持 dirty
        assert "dev/KAUNetILT.py" in git(git_tmp_domain, "status", "--porcelain")

    def test_create_is_idempotent_on_restart(self, wtm):
        m1 = wtm.create("EXP-0042")
        m2 = wtm.create("EXP-0042")  # 断点恢复：再次 create 应 adopt，不报错
        assert m1 == m2
        assert Path(m2["worktree_path"]).exists()


class TestCommitChange:
    def test_commit_change_message_matches_spec_103(self, wtm):
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        (wt / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# corner-aware\n", encoding="utf-8")
        wtm.commit_change("EXP-0042", ["dev/KAUNetILT.py"], plan=_plan())
        msg = git(wt, "log", "-1", "--format=%B")
        assert msg.startswith("[EXP-0042][LOSS_CHANGE] Boundary weighting improves local contour accuracy")
        assert "Goal: GOAL-ILT-001" in msg
        assert "Parent: EXP-0038" in msg
        assert "Hypothesis: Boundary weighting improves local contour accuracy" in msg
        assert "Files: dev/KAUNetILT.py" in msg
        assert "Constitution:" in msg

    def test_commit_change_excludes_untracked_artifacts(self, wtm):
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        (wt / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# v2\n", encoding="utf-8")
        (wt / "checkpoints").mkdir()
        (wt / "checkpoints" / "foo.pt").write_bytes(b"ckpt")
        (wt / "logs").mkdir()
        (wt / "logs" / "x.log").write_text("training log", encoding="utf-8")
        sha = wtm.commit_change("EXP-0042", ["dev/KAUNetILT.py"], plan=_plan())
        # 提交只含声明文件
        names = git(wt, "show", "--name-only", "--format=", sha).split()
        assert names == ["dev/KAUNetILT.py"]
        # 产物保持未跟踪（-uall 展开未跟踪目录，逐个文件断言）
        st = git(wt, "status", "--porcelain", "-uall")
        assert "checkpoints/foo.pt" in st and "logs/x.log" in st


class TestRollback:
    def test_rollback_resets_removes_worktree_deletes_branch(self, wtm, git_tmp_domain):
        baseline = (git_tmp_domain / "dev" / "KAUNetILT.py").read_text(encoding="utf-8")
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        (wt / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# changed\n", encoding="utf-8")
        wtm.commit_change("EXP-0042", ["dev/KAUNetILT.py"], plan=_plan())
        # worktree 存在且分支存在
        assert wt.exists()
        assert git_optional(git_tmp_domain, "rev-parse", "--verify", "refs/heads/exp/EXP-0042") is not None
        # rollback：reset + 物理删除
        report = wtm.rollback("EXP-0042")
        assert report["status"] == "DISCARDED"
        assert not wt.exists()
        # 无 EXP-0042 残留 worktree（list() 恒含主工作树本身）
        assert not any("EXP-0042" in w["worktree_path"] for w in wtm.list())
        assert git_optional(git_tmp_domain, "rev-parse", "--verify", "refs/heads/exp/EXP-0042") is None
        # 主树不受影响
        assert (git_tmp_domain / "dev" / "KAUNetILT.py").read_text(encoding="utf-8") == baseline

    def test_rollback_keep_branch_for_archive(self, wtm, git_tmp_domain):
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        (wt / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# changed\n", encoding="utf-8")
        wtm.commit_change("EXP-0042", ["dev/KAUNetILT.py"], plan=_plan())
        report = wtm.rollback("EXP-0042", keep_branch=True)
        assert report["status"] == "DISCARDED"
        assert not wt.exists()  # worktree 已删
        assert git_optional(git_tmp_domain, "rev-parse", "--verify", "refs/heads/exp/EXP-0042") is not None


class TestMergeBack:
    def test_merge_back_ff_when_main_clean(self, wtm, git_tmp_domain):
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        (wt / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# v2\n", encoding="utf-8")
        sha = wtm.commit_change("EXP-0042", ["dev/KAUNetILT.py"], plan=_plan())
        report = wtm.merge_back("EXP-0042", ["dev/KAUNetILT.py"])
        assert report["status"] == "MERGED"
        assert report["detail"] == "fast-forward"
        # main 前进到实验 commit
        assert git(git_tmp_domain, "rev-parse", "HEAD") == sha
        # worktree 已删 + 分支已删 + 改动已入主树
        assert not Path(meta["worktree_path"]).exists()
        assert git_optional(git_tmp_domain, "rev-parse", "--verify", "refs/heads/exp/EXP-0042") is None
        assert "v2" in (git_tmp_domain / "dev" / "KAUNetILT.py").read_text(encoding="utf-8")

    def test_merge_back_dirty_collision_returns_pending(self, wtm, git_tmp_domain):
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        (wt / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# v2\n", encoding="utf-8")
        wtm.commit_change("EXP-0042", ["dev/KAUNetILT.py"], plan=_plan())
        # main 工作树在同一文件上有未提交改动 → 冲突
        (git_tmp_domain / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# human wip\n", encoding="utf-8")
        report = wtm.merge_back("EXP-0042", ["dev/KAUNetILT.py"])
        assert report["status"] == "MERGE_PENDING"
        assert "dev/KAUNetILT.py" in report["detail"]
        # 不强制清理：branch/worktree 保留，main 改动保留
        assert Path(meta["worktree_path"]).exists()
        assert git_optional(git_tmp_domain, "rev-parse", "--verify", "refs/heads/exp/EXP-0042") is not None
        assert "human wip" in (git_tmp_domain / "dev" / "KAUNetILT.py").read_text(encoding="utf-8")

    def test_merge_back_nonff_via_merge_commit(self, wtm, git_tmp_domain):
        meta = wtm.create("EXP-0042")
        wt = Path(meta["worktree_path"])
        # main 前进：提交一个与实验不重叠的改动
        (git_tmp_domain / "dev" / "swin.py").write_text("class SwinILT:\n    pass\n# main advanced\n", encoding="utf-8")
        git(git_tmp_domain, "add", "dev/swin.py")
        git(git_tmp_domain, "commit", "-q", "-m", "main advanced")
        # 实验分支提交
        (wt / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# v2\n", encoding="utf-8")
        wtm.commit_change("EXP-0042", ["dev/KAUNetILT.py"], plan=_plan())
        report = wtm.merge_back("EXP-0042", ["dev/KAUNetILT.py"])
        assert report["status"] == "MERGED"
        assert report["detail"] == "merge-commit"
        # main HEAD 是 merge commit（2 parents）：一个 main advanced，一个实验 commit
        parents = git(git_tmp_domain, "rev-parse", "HEAD^1", "HEAD^2").splitlines()
        assert len(parents) == 2
        # worktree 已删
        assert not Path(meta["worktree_path"]).exists()
