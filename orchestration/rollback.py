"""RollbackExecutor — 确定性回滚 (Spec §10.4, grill-me 定案)。

触发源: decision_engine (run 失败/主指标回归/primary_floor) / preflight FAILED /
       runner INVALID / reviewer INVALID。
动作 (Q3 提交纪律)：
  - in-place (配置级): git checkout HEAD -- <changed_files>  — 撤销未提交的工作树改动，不污染 git 历史
  - worktree (代码级): git reset --hard <parent_commit>     — 丢弃该实验 commit
已注册 artifact 不删除（宪法：不得删注册 artifact），只标记不晋级。
Registry 记 ROLLED_BACK 状态 + ROLLBACK 决策；状态机 → ROLLBACK → IDLE。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from orchestration._common import load_yaml

VERDICT_ROLLED_BACK = "ROLLED_BACK"
VERDICT_ROLLBACK_FAILED = "ROLLBACK_FAILED"


class RollbackExecutor:
    """确定性回滚执行器：撤销代码/config 改动 + registry 记账 + 状态机收尾。"""

    def __init__(self, framework_root: str | Path, domain_repo_root: str | Path | None = None):
        self.root = Path(framework_root)
        self.domain_root = Path(domain_repo_root) if domain_repo_root else self._resolve_domain_root()

    def _resolve_domain_root(self) -> Path:
        try:
            dom = load_yaml(self.root / "policies" / "domain" / "ai_ilt.yaml")
            rel = dom.get("repo_root", "../codes/lithobench-main")
        except Exception:
            rel = "../codes/lithobench-main"
        return (self.root / rel).resolve()

    # ------------------------------------------------------------------ #
    # git 原语
    # ------------------------------------------------------------------ #

    def _git(self, cwd: str | Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True, text=True, check=True, encoding="utf-8", errors="replace",
        ).stdout.strip()

    # ------------------------------------------------------------------ #
    # 撤销动作
    # ------------------------------------------------------------------ #

    def _revert_inplace(self, changed_files: list[str]) -> tuple[str, str]:
        """配置级：git checkout HEAD -- <files>（撤销未提交工作树改动）。"""
        if not changed_files:
            return "noop", "无 changed_files，无需撤销"
        self._git(self.domain_root, "checkout", "HEAD", "--", *changed_files)
        return "inplace_checkout", f"git -C {self.domain_root} checkout HEAD -- {changed_files}"

    def _reset_worktree(self, worktree_path: str | Path, parent_commit: str) -> tuple[str, str]:
        """代码级：git reset --hard <parent_commit>（丢弃该实验 commit）。"""
        self._git(worktree_path, "reset", "--hard", parent_commit)
        return "worktree_reset", f"git -C {worktree_path} reset --hard {parent_commit}"

    # ------------------------------------------------------------------ #
    # 主入口
    # ------------------------------------------------------------------ #

    def execute(
        self,
        *,
        experiment_id: str,
        reason: str,
        mode: str = "inplace",
        changed_files: list[str] | None = None,
        worktree_path: str | Path | None = None,
        parent_commit: str | None = None,
        registry=None,
        state_manager=None,
        from_state: str | None = None,
    ) -> dict:
        """执行回滚。返回 {status, action, detail, experiment_id}。

        mode="inplace"（默认）→ git checkout 撤销工作树改动；
        mode="worktree" → git reset 丢弃实验 commit。
        """
        # 缺必需参数 = 调用方 bug，直接抛（不吞）；运行时 git 失败才返回 ROLLBACK_FAILED
        if mode == "worktree" and (not worktree_path or not parent_commit):
            raise ValueError("worktree 模式需要 worktree_path + parent_commit")

        action, detail = "", ""
        try:
            if mode == "worktree":
                action, detail = self._reset_worktree(worktree_path, parent_commit)
            else:
                action, detail = self._revert_inplace(changed_files or [])
            status = VERDICT_ROLLED_BACK
        except Exception as e:  # 回滚本身失败必须显式暴露，不静默吞掉
            status = VERDICT_ROLLBACK_FAILED
            detail = f"{action} 失败: {e}"

        # registry 记账：状态 ROLLED_BACK + 决策 ROLLBACK（decided_by=rollback_executor）
        if registry is not None:
            registry.update_status(experiment_id, status)
            registry.insert_decision(
                experiment_id,
                "ROLLBACK",
                reason=f"rollback:{reason} | {detail}",
                decided_by="rollback_executor",
            )

        # 状态机收尾：<from_state> → ROLLBACK → IDLE
        if state_manager is not None and from_state is not None:
            state_manager.transition(from_state, "ROLLBACK", {"experiment_id": experiment_id})
            state_manager.transition("ROLLBACK", "IDLE", {"experiment_id": experiment_id})

        return {"status": status, "action": action, "detail": detail, "experiment_id": experiment_id}
