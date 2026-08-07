"""WorktreeManager — 逐实验 git 提交 + worktree 隔离 (Spec §10.1-10.3, PRD M8 扩展)。

生命周期（Spec §10.2）：create → commit_change → rollback / merge_back。
  - create:        git worktree add -b exp/EXP-XXXX workspaces/EXP-XXXX <base>（幂等，断点恢复 adopt）
  - commit_change: 仅 staged 声明的 changed_files，绝不 add .；消息遵循 Spec §10.3
                   （`[EXP-XXXX][TYPE]` 标题 + Goal/Parent/Hypothesis/Files/Constitution 行）
  - rollback:      git reset --hard <parent_commit> + worktree remove --force + branch -D
  - merge_back:    优先 fast-forward；main 前进时在主树创建 merge commit；dirty 冲突 → MERGE_PENDING
                   （不强制清理用户主工作树改动，转人工）

职责边界（与 RollbackExecutor 分工）：
  - RollbackExecutor.execute(mode="worktree") = 纯原语：reset --hard + registry 记账 + 状态机收尾。
  - WorktreeManager.rollback = 物理 teardown（worktree remove / branch delete）+ 元数据清理。
  两者独立调用，单一职责，不重复记账。

元数据持久化到 state/worktree_state.json（运行时生成，.gitignore 排除）；
create() 幂等：崩溃重启后再次 create() 会 adopt 已存在的 branch/worktree 并返回一致元数据，
因此 watchdog/restart 只需重新 create()，无需改 runner（RunSpec.workspace 已指向 worktree 绝对路径）。
"""

from __future__ import annotations

from pathlib import Path

from orchestration._common import (
    changed_files as _changed_files,
)
from orchestration._common import (
    current_commit,
    git,
    git_optional,
    load_json,
    write_json,
)
from orchestration.schema import ExperimentPlan


class WorktreeManager:
    """管理单个领域仓库上的逐实验 git 分支 + worktree 生命周期。"""

    def __init__(
        self,
        framework_root: str | Path,
        domain_repo_root: str | Path | None = None,
        base_branch: str = "main",
    ) -> None:
        self.root = Path(framework_root)
        self.domain_root = Path(domain_repo_root) if domain_repo_root else self._resolve_domain_root()
        self.base_branch = base_branch
        self.workspaces_dir = self.root / "workspaces"
        self._state_file = self.root / "state" / "worktree_state.json"

    # ------------------------------------------------------------------ #
    # 解析 / 路径
    # ------------------------------------------------------------------ #

    def _resolve_domain_root(self) -> Path:
        from orchestration._common import load_yaml

        try:
            dom = load_yaml(self.root / "policies" / "domain" / "ai_ilt.yaml")
            rel = dom.get("repo_root", "../codes/lithobench-main")
        except Exception:
            rel = "../codes/lithobench-main"
        return (self.root / rel).resolve()

    def _branch(self, experiment_id: str) -> str:
        return f"exp/{experiment_id}"

    def _worktree_path(self, experiment_id: str) -> Path:
        # 绝对路径（相对路径会相对 domain repo cwd 解析，落错位置）
        return (self.workspaces_dir / experiment_id).resolve()

    def _git(self, cwd: str | Path, *args: str) -> str:
        return git(cwd, *args)

    def _git_optional(self, cwd: str | Path, *args: str) -> str | None:
        return git_optional(cwd, *args)

    # ------------------------------------------------------------------ #
    # 元数据持久化（state/worktree_state.json）
    # ------------------------------------------------------------------ #

    def _read_state(self) -> dict:
        if not self._state_file.exists():
            return {}
        try:
            return load_json(self._state_file)
        except Exception:
            return {}

    def _write_state(self, data: dict) -> None:
        write_json(self._state_file, data)

    def _record(self, experiment_id: str, meta: dict) -> None:
        st = self._read_state()
        st[experiment_id] = meta
        self._write_state(st)

    def _drop(self, experiment_id: str) -> None:
        st = self._read_state()
        st.pop(experiment_id, None)
        self._write_state(st)

    def meta(self, experiment_id: str) -> dict:
        """读取某实验的 worktree 元数据（无 → {}）。"""
        return self._read_state().get(experiment_id, {})

    # ------------------------------------------------------------------ #
    # create
    # ------------------------------------------------------------------ #

    def _resolve_base(self, base_branch: str | None) -> str:
        """解析创建基准分支；不存在则回退到 domain repo 当前分支（容错默认分支名差异）。"""
        branch = base_branch or self.base_branch
        if self._git_optional(self.domain_root, "rev-parse", "--verify", f"refs/heads/{branch}") is not None:
            return branch
        cur = self._git_optional(self.domain_root, "symbolic-ref", "--short", "HEAD")
        return cur or branch

    def create(self, experiment_id: str, *, base_branch: str | None = None) -> dict:
        """幂等创建分支 exp/EXP-XXXX + worktree workspaces/EXP-XXXX。

        返回 {"branch", "worktree_path", "base_commit", "parent_commit"}。
        parent_commit 是回滚的 reset 目标（= 实验 commit 的父 commit）。
        若 branch/worktree 已存在（崩溃重启），adopt 并返回一致元数据。
        """
        base = self._resolve_base(base_branch)
        branch = self._branch(experiment_id)
        wt = self._worktree_path(experiment_id)
        base_commit = self._git_optional(self.domain_root, "rev-parse", "HEAD")
        if not base_commit:
            raise RuntimeError(f"domain repo 无提交，无法建 worktree: {self.domain_root}")

        if self._git_optional(self.domain_root, "rev-parse", "--verify", f"refs/heads/{branch}") is not None:
            if wt.exists():
                # adopt：恢复已存在 worktree 的元数据
                parent = self._git_optional(wt, "rev-parse", "HEAD~1") or base_commit
                meta = {
                    "branch": branch, "worktree_path": str(wt),
                    "base_commit": base_commit, "parent_commit": parent,
                }
                self._record(experiment_id, meta)
                return meta
            # branch 存在但 worktree 目录丢失 → 重建 worktree（不加 -b）
            self.workspaces_dir.mkdir(parents=True, exist_ok=True)
            self._git(self.domain_root, "worktree", "add", str(wt), branch)
        else:
            self.workspaces_dir.mkdir(parents=True, exist_ok=True)
            self._git(self.domain_root, "worktree", "add", "-b", branch, str(wt), base)

        parent_commit = self._git(self.domain_root, "rev-parse", branch)
        meta = {
            "branch": branch, "worktree_path": str(wt),
            "base_commit": base_commit, "parent_commit": parent_commit,
        }
        self._record(experiment_id, meta)
        return meta

    # ------------------------------------------------------------------ #
    # commit_change
    # ------------------------------------------------------------------ #

    def commit_change(
        self,
        experiment_id: str,
        changed_files: list[str],
        *,
        plan: ExperimentPlan | None = None,
        summary: str | None = None,
        goal: str = "",
        hypothesis: str = "",
        parent: str | None = None,
        constitution_version: str | None = None,
    ) -> str:
        """在 worktree 内提交改动，仅 staged 声明的 changed_files。返回新 commit sha。

        - 绝不 `git add .` / `-A`：未跟踪的训练产物/checkpoint/log 不得进 git
          （Spec §10.3：大型产物写入 Artifact Store + Registry URI/hash）。
        - 消息遵循 Spec §10.3 格式（_format_commit_message）。
        """
        meta = self.meta(experiment_id)
        wt = Path(meta.get("worktree_path") or self._worktree_path(experiment_id))
        if not wt.exists() or self._git_optional(wt, "rev-parse", "--verify", "HEAD") is None:
            raise RuntimeError(f"worktree 不存在，无法提交: {wt}")

        # 确保 git 身份（worktree 共享 domain repo config；未配置则补框架默认身份）
        if not self._git_optional(self.domain_root, "config", "user.email"):
            self._git(self.domain_root, "config", "user.email", "loop@localhost")
            self._git(self.domain_root, "config", "user.name", "Loop Engine")

        files = [f for f in (changed_files or []) if f]
        if not files:
            raise ValueError("commit_change 需要至少一个 changed_file")
        message = self._format_commit_message(
            experiment_id, files, plan=plan, summary=summary, goal=goal,
            hypothesis=hypothesis, parent=parent, constitution_version=constitution_version,
        )
        self._git(wt, "add", "--", *files)
        self._git(wt, "commit", "-m", message)
        sha = self._git(wt, "rev-parse", "HEAD")
        if meta:
            meta["commit"] = sha
            self._record(experiment_id, meta)
        return sha

    def _format_commit_message(
        self,
        experiment_id: str,
        changed_files: list[str],
        *,
        plan: ExperimentPlan | None = None,
        summary: str | None = None,
        goal: str = "",
        hypothesis: str = "",
        parent: str | None = None,
        constitution_version: str | None = None,
    ) -> str:
        """Spec §10.3 commit 消息：[EXP-XXXX][TYPE] 标题 + Goal/Parent/Hypothesis/Files/Constitution 行。"""
        exp_type = plan.type if plan else "CHANGE"
        if not summary:
            if plan and plan.hypothesis:
                summary = plan.hypothesis.strip()
            elif plan and plan.changes:
                summary = list(plan.changes.keys())[0]
            else:
                summary = changed_files[0]
        title = f"[{experiment_id}][{exp_type}] {summary}"
        lines = [
            title,
            "",
            f"Goal: {goal or (plan.goal_id if plan else '') or '-'}",
            f"Parent: {parent or (plan.parent_run_id if plan else '') or '-'}",
            f"Hypothesis: {hypothesis or (plan.hypothesis if plan else '') or '-'}",
            f"Files: {', '.join(changed_files)}",
            f"Constitution: {constitution_version or self._constitution_version()}",
        ]
        return "\n".join(lines)

    def _constitution_version(self) -> str:
        try:
            return str(load_json(self.root / "state" / "constitution_manifest.json").get("constitution_version", "1"))
        except Exception:
            return "1"

    # ------------------------------------------------------------------ #
    # rollback（物理 teardown）
    # ------------------------------------------------------------------ #

    def rollback(self, experiment_id: str, *, parent_commit: str | None = None, keep_branch: bool = False) -> dict:
        """丢弃实验：reset worktree 到 parent_commit（幂等，RollbackExecutor 已 reset 也 OK）
        + worktree remove --force + branch -D（除非 keep_branch，供 Archive 选项）。
        返回 {"status": "DISCARDED", "branch", "worktree_path"}。
        注意：已注册 artifact 不删除（宪法：不得删注册 artifact），须位于 worktree 之外。
        """
        branch = self._branch(experiment_id)
        wt = self._worktree_path(experiment_id)
        parent = parent_commit or self.meta(experiment_id).get("parent_commit")
        if parent and wt.exists():
            self._git_optional(wt, "reset", "--hard", parent)
        if wt.exists():
            self._git_optional(self.domain_root, "worktree", "remove", "--force", str(wt))
        if not keep_branch:
            self._git_optional(self.domain_root, "branch", "-D", branch)
        self._drop(experiment_id)
        return {"status": "DISCARDED", "branch": branch, "worktree_path": str(wt)}

    # ------------------------------------------------------------------ #
    # merge_back（KEEP 收尾）
    # ------------------------------------------------------------------ #

    def merge_back(
        self,
        experiment_id: str,
        changed_files: list[str],
        *,
        keep_branch: bool = False,
    ) -> dict:
        """合并 exp/EXP-XXXX 回 base_branch，然后移除 worktree。

        返回 {"status": "MERGED"|"MERGE_PENDING", "merge_commit", "branch", "worktree_path", "detail"}。
        策略：
          1. main 工作树 dirty 与实验 changed_files 重叠 → MERGE_PENDING（不强制清理，转人工）。
          2. 优先 fast-forward（main 停在 parent_commit）。
          3. 非 ff（main 前进）：在主树创建 merge commit；合并失败则 abort 恢复主树 → MERGE_PENDING。
        """
        branch = self._branch(experiment_id)
        wt = self._worktree_path(experiment_id)
        dirty = set(_changed_files(self.domain_root))
        colliding = sorted(f for f in (changed_files or []) if f in dirty)
        if colliding:
            return {
                "status": "MERGE_PENDING", "merge_commit": None, "branch": branch,
                "worktree_path": str(wt),
                "detail": f"main 工作树存在与实验重叠的未提交改动: {colliding}",
            }

        # 1) fast-forward（不触碰不在合并集内的文件，无关 dirty 文件不阻塞）
        if self._git_optional(self.domain_root, "merge", "--ff-only", branch) is not None:
            merge_commit = current_commit(self.domain_root)
            self._teardown(experiment_id, keep_branch=keep_branch)
            return {
                "status": "MERGED", "merge_commit": merge_commit, "branch": branch,
                "worktree_path": str(wt), "detail": "fast-forward",
            }

        # 2) 非 ff：主树创建 merge commit；失败务必 abort 恢复主树（不残留 MERGE_HEAD/冲突标记）
        msg = f"Merge {branch} into {self.base_branch}"
        if self._git_optional(self.domain_root, "merge", "--no-ff", branch, "-m", msg) is not None:
            merge_commit = current_commit(self.domain_root)
            self._teardown(experiment_id, keep_branch=keep_branch)
            return {
                "status": "MERGED", "merge_commit": merge_commit, "branch": branch,
                "worktree_path": str(wt), "detail": "merge-commit",
            }

        # 合并失败（冲突或工作树阻塞）→ 确保主树恢复
        self._git_optional(self.domain_root, "merge", "--abort")
        return {
            "status": "MERGE_PENDING", "merge_commit": None, "branch": branch,
            "worktree_path": str(wt), "detail": "无法自动合并（冲突或工作树阻塞）",
        }

    def _teardown(self, experiment_id: str, *, keep_branch: bool = False) -> None:
        """合并完成后移除 worktree + 删除 branch + 清理元数据。"""
        wt = self._worktree_path(experiment_id)
        self._git_optional(self.domain_root, "worktree", "remove", "--force", str(wt))
        if not keep_branch:
            self._git_optional(self.domain_root, "branch", "-d", self._branch(experiment_id))
        self._drop(experiment_id)

    # ------------------------------------------------------------------ #
    # 审计 / 健康检查
    # ------------------------------------------------------------------ #

    def list(self) -> list[dict]:
        """对照 `git worktree list --porcelain` 返回 worktree 清单（审计/健康用）。"""
        out = self._git_optional(self.domain_root, "worktree", "list", "--porcelain")
        result: list[dict] = []
        if out is None:
            return result
        current: dict = {}
        for line in out.splitlines():
            if not line.strip():
                if current:
                    result.append(current)
                    current = {}
                continue
            key, _, val = line.partition(" ")
            if key == "worktree":
                current["worktree_path"] = val
            elif key == "branch":
                current["branch"] = val.replace("refs/heads/", "")
            elif key == "HEAD":
                current["head"] = val
        if current:
            result.append(current)
        return result


__all__ = ["WorktreeManager"]
