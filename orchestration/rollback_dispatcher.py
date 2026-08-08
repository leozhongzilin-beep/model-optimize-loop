"""RollbackDispatcher — 程序化回滚调度层 (PRD: rollback-dispatch-autonomous-loop, Milestone 1+2)。

五类回滚触发源（decision_engine / preflight / runner / reviewer / watchdog）统一入口，
自动串接 RollbackExecutor 撤销动作 + registry 记账 + 状态机收尾 + WorktreeManager 物理 teardown：
  1. 幂等守卫：experiment 已 ROLLED_BACK / ROLLBACK_EXHAUSTED → noop
     （防 reviewer/watchdog 双触发源并发回滚 / watchdog 每 30min 重复触发）
  2. from_state 从 active_run.json 推断（state → previous_state → fail-loud），
     消除测试 harness / SKILL 里的硬编码
  3. 模式判定：WorktreeManager.meta 含 worktree_path + parent_commit → worktree；
     否则 inplace（必须显式传 changed_files，还原范围限定声明文件）
  4. MVP 2 失败兜底：回滚失败自动重试 N 次（max_retries=3，含首次），
     中间重试不产生重复决策/状态噪音；全部失败 → ROLLBACK_EXHAUSTED 转人工
     （registry 状态 + 审计事件 + active_run recovery_action），worktree 保留供诊断

decision_engine.evaluate 保持纯函数不变，调度在判定之外（PRD out-of-scope）。
watchdog 触发源已在 Milestone 2 接线（RESTART_EXHAUSTED → dispatch(source="watchdog")）。
"""

from __future__ import annotations

import time
from pathlib import Path

from orchestration._common import git_optional
from orchestration.registry import Registry
from orchestration.rollback import VERDICT_ROLLBACK_FAILED, VERDICT_ROLLED_BACK, RollbackExecutor
from orchestration.state_manager import _TRANSITIONS, StateManager
from orchestration.worktree import WorktreeManager

# 回滚合法源状态集：_TRANSITIONS 中 "ROLLBACK" 可达的状态（CREATE_WORKSPACE / APPLY_CHANGES /
# PREFLIGHT_REVIEW / COMMIT_CHANGE / RUN_TRAINING / DIAGNOSE_FAILURE / RUN_EVALUATION /
# POST_RUN_REVIEW 共 8 个）。单一数据源 = state_manager 转换表，防调度层凭记忆写死。
ROLLBACK_SOURCE_STATES = frozenset(
    src for src, targets in _TRANSITIONS.items() if "ROLLBACK" in targets
)

# 五类触发源；watchdog 接线在 Milestone 2，此处仅校验合法取值。
ROLLBACK_SOURCES = ("decision_engine", "preflight", "runner", "reviewer", "watchdog")


class RollbackDispatcher:
    """统一回滚调度入口：触发源 → 撤销动作 → registry 记账 → 状态机收尾 → 物理 teardown。"""

    def __init__(self, framework_root: str | Path, domain_repo_root: str | Path | None = None):
        self.root = Path(framework_root)
        self.domain_root = Path(domain_repo_root) if domain_repo_root else self._resolve_domain_root()
        self.registry = Registry(self.root / "registry")
        self.state_manager = StateManager(self.root / "state")
        self.worktree_manager = WorktreeManager(self.root, domain_repo_root=self.domain_root)

    def _resolve_domain_root(self) -> Path:
        from orchestration._common import load_yaml

        try:
            dom = load_yaml(self.root / "policies" / "domain" / "ai_ilt.yaml")
            rel = dom.get("repo_root", "../codes/lithobench-main")
        except Exception:
            rel = "../codes/lithobench-main"
        return (self.root / rel).resolve()

    # ------------------------------------------------------------------ #
    # from_state 推断（MVP 6）
    # ------------------------------------------------------------------ #

    def _resolve_from_state(self, state_manager: StateManager | None = None) -> str:
        """从 active_run.json 推断回滚源状态（消除调用方硬编码）。

        state 为 ROLLBACK 合法源 → 用之；否则回退 previous_state；均非法 /
        无 active_run → fail-loud（误判会记错审计、异常中断，宁可抛）。
        """
        sm = state_manager or self.state_manager
        active = sm.restore()
        if active is None:
            raise RuntimeError("无法推断回滚源状态: active_run.json 不存在（无活动 run）")
        for key in ("state", "previous_state"):
            s = active.get(key)
            if s in ROLLBACK_SOURCE_STATES:
                return s
        raise RuntimeError(
            f"无法从 active_run.json 推断回滚源状态（state={active.get('state')!r} "
            f"previous_state={active.get('previous_state')!r} 均非 ROLLBACK 合法源）: {active}"
        )

    # ------------------------------------------------------------------ #
    # 主入口：dispatch_rollback（MVP 1 + MVP 4 的 worktree 分支）
    # ------------------------------------------------------------------ #

    def dispatch_rollback(
        self,
        *,
        experiment_id: str,
        reason: str,
        source: str = "decision_engine",
        changed_files: list[str] | None = None,
        next_experiment: dict | None = None,
        registry: Registry | None = None,
        state_manager: StateManager | None = None,
        worktree_manager: WorktreeManager | None = None,
        max_retries: int = 3,
        retry_delay_s: float = 0.0,
    ) -> dict:
        """统一回滚入口。返回 {status, action, detail, experiment_id, mode, source, from_state, attempts, max_retries}。

        status ∈ ROLLED_BACK | ROLLBACK_EXHAUSTED | ROLLBACK_FAILED | NOOP（幂等守卫）。
        - MVP 2 失败兜底：失败自动重试 max_retries 次（含首次，默认 3）；中间重试不记账，
          最后一次结果记账一次（避免重试产生重复决策/状态噪音、膨胀 no_improvement_rounds）。
        - 全部失败 → ROLLBACK_EXHAUSTED（registry 状态 + 审计事件 + recovery_action 转人工），
          worktree 模式保留 worktree 供诊断/人工接管。
        - 缺必需参数 = 调用方 bug → raise ValueError；运行时 git 失败 → ROLLBACK_EXHAUSTED。
        - next_experiment（M5 REVISION_PACKAGE 生命周期）：回滚成功（撤销+记账+状态机收尾）后
          透传进 active_run.json，供下一轮 FORM_HYPOTHESIS 读取（PRD §4）。
        """
        if source not in ROLLBACK_SOURCES:
            raise ValueError(f"未知回滚触发源: {source}")
        reg = registry or self.registry
        sm = state_manager or self.state_manager
        wtm = worktree_manager or self.worktree_manager

        # 幂等守卫：已 ROLLED_BACK / ROLLBACK_EXHAUSTED → noop
        # （防 reviewer/watchdog 双触发源并发回滚；防 watchdog 每 30min 对耗尽 run 重复触发）
        # M1（code-review）：已 ROLLED_BACK 的 NOOP 也须透传 next_experiment——双触发源并发
        # （reviewer/watchdog 先回滚、decision_engine 后到）时 REVISION_PACKAGE 指令不因 NOOP 丢失；
        # 已 ROLLBACK_EXHAUSTED（方向终结转人工）不透传，不得复活已舍弃方向。
        rec = reg.get_experiment(experiment_id)
        if rec is not None and rec.get("status") in ("ROLLED_BACK", "ROLLBACK_EXHAUSTED"):
            already = rec.get("status") == "ROLLED_BACK"
            if already and next_experiment:
                sm.persist_next_experiment(next_experiment)
            return {
                "status": "NOOP",
                "action": "already_rolled_back" if already else "already_exhausted",
                "detail": (f"{experiment_id} 已 ROLLED_BACK，跳过重复回滚"
                           if already
                           else f"{experiment_id} 已 ROLLBACK_EXHAUSTED（转人工），跳过重复回滚"),
                "experiment_id": experiment_id, "mode": "noop",
                "source": source, "from_state": None,
                "attempts": 0, "max_retries": max_retries,
            }

        from_state = self._resolve_from_state(sm)
        meta = wtm.meta(experiment_id)
        ex = RollbackExecutor(self.root, domain_repo_root=self.domain_root)

        if meta.get("worktree_path") and meta.get("parent_commit"):
            mode = "worktree"
            ex_kwargs = {
                "mode": "worktree",
                "worktree_path": meta["worktree_path"],
                "parent_commit": meta["parent_commit"],
                "changed_files": changed_files or [],
            }
        else:
            mode = "inplace"
            if not changed_files:
                raise ValueError(
                    f"inplace 回滚需要显式 changed_files（还原范围限定声明文件）: {experiment_id}"
                )
            ex_kwargs = {"mode": "inplace", "changed_files": changed_files}

        # 重试循环（MVP 2）：第 1 次与最后一次尝试记账，中间重试不记账
        rpt = None
        attempt = 0
        for attempt in range(1, max_retries + 1):
            record = (attempt == 1) or (attempt == max_retries)
            rpt = ex.execute(
                experiment_id=experiment_id, reason=reason,
                registry=reg if record else None,
                state_manager=sm if record else None,
                from_state=from_state, **ex_kwargs,
            )
            if rpt["status"] == VERDICT_ROLLED_BACK:
                break
            if attempt < max_retries and retry_delay_s > 0:
                time.sleep(retry_delay_s)

        # 物理 teardown 仅在回滚成功时执行：失败保留 worktree 供诊断/人工接管
        if rpt["status"] == VERDICT_ROLLED_BACK and mode == "worktree":
            wtm.rollback(experiment_id)

        # 全部尝试失败 → 升级 ROLLBACK_EXHAUSTED（转人工，暂停 loop，不再悬空）
        if rpt["status"] == VERDICT_ROLLBACK_FAILED:
            rpt = self._escalate_exhausted(
                experiment_id=experiment_id, reason=reason, source=source,
                mode=mode, reg=reg, sm=sm, from_state=from_state,
                attempts=attempt, max_retries=max_retries, last_rpt=rpt,
            )

        # M5 REVISION_PACKAGE 生命周期：回滚成功 → next_experiment 透传进 active_run.json，
        # 下一轮 FORM_HYPOTHESIS 读取（PRD §4）。耗尽/失败不透传（方向已终结）。
        # 幂等 NOOP 分支已在守卫内单独透传（M1），此处仅覆盖实际 ROLLED_BACK 路径。
        if next_experiment and rpt["status"] == VERDICT_ROLLED_BACK:
            sm.persist_next_experiment(next_experiment)

        return {**rpt, "mode": mode, "source": source, "from_state": from_state,
                "attempts": attempt, "max_retries": max_retries}

    def _escalate_exhausted(
        self,
        *,
        experiment_id: str,
        reason: str,
        source: str,
        mode: str,
        reg: Registry,
        sm: StateManager,
        from_state: str,
        attempts: int,
        max_retries: int,
        last_rpt: dict,
    ) -> dict:
        """全部重试失败 → ROLLBACK_EXHAUSTED：registry 状态 + 审计事件 + recovery_action 转人工。

        状态机已由最后一次 execute 收尾到 IDLE；此处叠加 recovery_action 作「暂停 loop 转人工」信号。
        """
        reg.update_status(experiment_id, "ROLLBACK_EXHAUSTED")
        reg.append_event({
            "experiment_id": experiment_id, "role": "rollback_dispatcher",
            "tool": "rollback_exhausted",
            "arguments_hash": reason[:80],
            "result_status": "ROLLBACK_EXHAUSTED",
            "duration_ms": 0,
        })
        sm.set_recovery_action("ROLLBACK_EXHAUSTED")
        # M3 报告通道：回滚耗尽 = 暂停 loop 转人工，必须入待通知队列（高风险结论送达用户）
        try:
            from orchestration.report_channel import ReportChannel

            ReportChannel(self.root).enqueue(
                level="high", title=f"ROLLBACK_EXHAUSTED: {experiment_id}",
                detail=(f"{experiment_id} 回滚耗尽（{attempts}/{max_retries} 次失败，source={source}）: "
                        f"{last_rpt.get('detail')}"),
                experiment_id=experiment_id, source="rollback_dispatcher",
            )
        except Exception:
            pass  # 通知失败不阻断调度主流程（审计事件已记录）
        return {
            "status": "ROLLBACK_EXHAUSTED", "action": last_rpt.get("action", ""),
            "detail": (f"{experiment_id} 回滚耗尽（{attempts}/{max_retries} 次失败，source={source}）: "
                       f"{last_rpt.get('detail')}"),
            "experiment_id": experiment_id,
        }

    # ------------------------------------------------------------------ #
    # in-place REJECT 还原（MVP 4）
    # ------------------------------------------------------------------ #

    def revert_inplace_reject(
        self,
        *,
        experiment_id: str,
        reason: str,
        changed_files: list[str] | None,
        registry: Registry | None = None,
    ) -> dict:
        """in-place 模式 REJECT 收尾：还原 changed_files 到 baseline。

        - worktree 模式 REJECT 不走此方法（main 从未被触碰，直接 WorktreeManager.rollback 丢弃）。
        - 不做 ROLLBACK 状态转换（状态机继续 BACK_PATH → NEXT_LOOP）；REJECT 决策已由
          decision_engine 记录，不重复记账（registry/state_manager 均不传）。
        - 非 git 域无可还原 baseline → 显式 SKIPPED（不假装回滚成功）。
        """
        files = [f for f in (changed_files or []) if f]
        if not files:
            return {
                "status": "NOOP", "action": "noop", "detail": "无 changed_files，无需还原",
                "experiment_id": experiment_id, "mode": "inplace", "source": "reject",
                "from_state": None,
            }
        if git_optional(self.domain_root, "rev-parse", "--git-dir") is None:
            return {
                "status": "SKIPPED", "action": "no_git_baseline",
                "detail": f"domain 非 git 仓库，无 baseline 可还原: {self.domain_root}",
                "experiment_id": experiment_id, "mode": "inplace", "source": "reject",
                "from_state": None,
            }
        ex = RollbackExecutor(self.root, domain_repo_root=self.domain_root)
        rpt = ex.execute(
            experiment_id=experiment_id, reason=reason, mode="inplace",
            changed_files=files, registry=None, state_manager=None,
        )
        status = "REVERTED" if rpt["status"] == "ROLLED_BACK" else rpt["status"]
        if registry is not None:
            registry.append_event({
                "experiment_id": experiment_id, "role": "rollback_dispatcher",
                "tool": "reject_inplace_revert", "result_status": status,
            })
        return {
            "status": status, "action": rpt["action"], "detail": rpt["detail"],
            "experiment_id": experiment_id, "mode": "inplace", "source": "reject",
            "from_state": None,
        }


__all__ = ["RollbackDispatcher", "ROLLBACK_SOURCES", "ROLLBACK_SOURCE_STATES"]
