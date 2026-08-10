"""M7: state_manager — 状态机 + research_state.json / active_run.json (PRD §4.3 M7, Spec §8)。

状态机: IDLE→LOAD_CONTEXT→VALIDATE_GOAL→SELECT_BASELINE→FORM_HYPOTHESIS→CREATE_PLAN→
CREATE_WORKSPACE→APPLY_CHANGES→PREFLIGHT_REVIEW→[COMMIT_CHANGE]→RUN_TRAINING→RUN_EVALUATION→
ANALYZE_RESULTS→POST_RUN_REVIEW→DECIDE→WRITE_MEMORY→UPDATE_STATE→IDLE/NEXT_LOOP。
worktree 实验在 PREFLIGHT_REVIEW 与 RUN_TRAINING 之间插入 COMMIT_CHANGE（Spec §10.2：
Apply→Preflight→Commit→Train）；in-place（配置级）实验保持 PREFLIGHT_REVIEW→RUN_TRAINING。
非法转换拒绝。系统重启后按 active_run.json 恢复。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from orchestration._common import load_json, write_json, write_text_atomic
from orchestration.decision_engine import ATTRIBUTION_EXHAUSTED_REASON
from orchestration.schema import BestRun, Decision, ResearchGoal, ResearchState, utcnow_iso

ALL_STATES = [
    "IDLE", "LOAD_CONTEXT", "VALIDATE_GOAL", "INITIAL_ASSESSMENT", "CREATE_RESEARCH_PLAN",
    "SELECT_BASELINE", "FORM_HYPOTHESIS",
    "CREATE_PLAN", "CREATE_WORKSPACE", "APPLY_CHANGES", "PREFLIGHT_REVIEW", "COMMIT_CHANGE",
    "RUN_TRAINING", "DIAGNOSE_FAILURE", "RUN_EVALUATION", "ANALYZE_RESULTS",
    "POST_RUN_REVIEW", "DECIDE", "STRATEGIC_REVIEW", "REVISE_PLAN", "PLAN_APPROVAL",
    "WRITE_MEMORY", "UPDATE_STATE", "ROLLBACK", "NEXT_LOOP",
]

_TRANSITIONS: dict[str, list[str]] = {
    "IDLE": ["LOAD_CONTEXT", "NEXT_LOOP"],
    "LOAD_CONTEXT": ["VALIDATE_GOAL"],
    "VALIDATE_GOAL": ["INITIAL_ASSESSMENT", "SELECT_BASELINE", "IDLE"],
    "INITIAL_ASSESSMENT": ["CREATE_RESEARCH_PLAN", "IDLE"],
    "CREATE_RESEARCH_PLAN": ["SELECT_BASELINE", "FORM_HYPOTHESIS", "IDLE"],
    "SELECT_BASELINE": ["FORM_HYPOTHESIS", "IDLE"],
    "FORM_HYPOTHESIS": ["CREATE_PLAN", "IDLE"],
    "CREATE_PLAN": ["CREATE_WORKSPACE", "IDLE"],
    "CREATE_WORKSPACE": ["APPLY_CHANGES", "ROLLBACK"],
    "APPLY_CHANGES": ["PREFLIGHT_REVIEW", "ROLLBACK"],
    "PREFLIGHT_REVIEW": ["RUN_TRAINING", "CREATE_PLAN", "ROLLBACK", "COMMIT_CHANGE"],
    "COMMIT_CHANGE": ["RUN_TRAINING", "ROLLBACK"],
    "RUN_TRAINING": ["RUN_EVALUATION", "DIAGNOSE_FAILURE", "ROLLBACK"],
    "DIAGNOSE_FAILURE": ["APPLY_CHANGES", "DECIDE", "ROLLBACK"],
    "RUN_EVALUATION": ["ANALYZE_RESULTS", "ROLLBACK"],
    "ANALYZE_RESULTS": ["POST_RUN_REVIEW"],
    "POST_RUN_REVIEW": ["DECIDE", "ROLLBACK"],
    "DECIDE": ["WRITE_MEMORY", "STRATEGIC_REVIEW", "IDLE", "NEXT_LOOP"],
    "STRATEGIC_REVIEW": ["REVISE_PLAN", "WRITE_MEMORY", "IDLE"],
    "REVISE_PLAN": ["PLAN_APPROVAL", "WRITE_MEMORY", "NEXT_LOOP", "IDLE"],
    "PLAN_APPROVAL": ["REVISE_PLAN", "WRITE_MEMORY", "IDLE"],
    "WRITE_MEMORY": ["UPDATE_STATE"],
    "UPDATE_STATE": ["IDLE", "NEXT_LOOP"],
    "ROLLBACK": ["IDLE"],
    "NEXT_LOOP": ["LOAD_CONTEXT"],
}


class StateManager:
    def __init__(self, state_dir: str | Path):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "research_state.json"
        self.active_run_file = self.dir / "active_run.json"

    # ------------------------------------------------------------------ #
    # research_state.json
    # ------------------------------------------------------------------ #

    def load_state(self) -> ResearchState:
        if not self.state_file.exists():
            return ResearchState(goal_id="")
        try:
            data = load_json(self.state_file)
            return ResearchState.model_validate(data)
        except Exception:
            return ResearchState(goal_id="")

    def save_state(self, state: ResearchState) -> None:
        state.updated_at = utcnow_iso()
        write_json(self.state_file, state.model_dump(mode="json"))

    # ------------------------------------------------------------------ #
    # blacklist（独立硬禁止层，grill-me F-Q7 定案）
    # 写入入口：kickoff 初始 / 运行中用户指令；不自动升级（v2 提议→确认）。
    # ------------------------------------------------------------------ #

    def add_blacklist(self, direction: str) -> None:
        """将某实验方向加入黑名单（人工主导权，写入 research_state.json）。"""
        state = self.load_state()
        if direction not in state.blacklist:
            state.blacklist = [*state.blacklist, direction]
            self.save_state(state)

    def remove_blacklist(self, direction: str) -> None:
        state = self.load_state()
        state.blacklist = [d for d in state.blacklist if d != direction]
        self.save_state(state)

    def apply_decision(
        self,
        decision: Decision,
        result: dict[str, Any],
        goal: ResearchGoal,
        duration_s: float = 0.0,
        single_seed: bool = False,
    ) -> ResearchState:
        """决策后推进 research_state.json（协议第 18 步 UPDATE_STATE）。

        - iterations_used: 每轮 +1（成败都算，消耗轮次/预算）
        - gpu_hours_used: 累加 duration_s / 3600
        - best_run: 仅 KEEP_AS_BEST 更新（metrics 只存标量）
        - no_improvement_rounds: KEEP_AS_BEST 归零，否则 +1（与 registry 连续非 KEEP 语义一致）
        - current_experiment_id / last_decision: 每轮更新
        """
        state = self.load_state()
        if state.goal_id and state.goal_id != goal.goal_id:
            raise ValueError(f"goal 不匹配: state={state.goal_id} != goal={goal.goal_id}")
        state.iterations_used += 1
        state.rounds_since_review += 1
        state.gpu_hours_used += duration_s / 3600.0
        if decision.decision == "KEEP_AS_BEST":
            state.best_run = BestRun(
                experiment_id=decision.experiment_id,
                metrics={
                    k: v for k, v in result.items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                },
                single_seed=single_seed,
            )
        state.no_improvement_rounds = (
            0 if decision.decision == "KEEP_AS_BEST" else state.no_improvement_rounds + 1
        )
        # M3 归因预算（Q10/Q11）：REVISION_PACKAGE +1；预算耗尽方向舍弃 → 归零；
        # 对策有效（Q20 晋级 KEEP_AS_BEST）→ 方向收敛归零。按方向独立：换 root_direction → 归零重计。
        # MEDIUM-3 修复：仅 Q20 revision-success 的 KEEP_AS_BEST 归零，普通晋级不得打断在途归因方向。
        nx = decision.next_experiment or {}
        if nx.get("type") == "REVISION_PACKAGE":
            rev_dir = nx.get("root_direction")
            if rev_dir and rev_dir != state.root_direction:
                state.attribution_rounds = 0  # 按方向独立：不同方向不共享预算
                state.root_direction = rev_dir
            state.attribution_rounds += 1  # REVISE 消耗归因轮次
        elif decision.decision == "REJECT" and decision.reason == ATTRIBUTION_EXHAUSTED_REASON:
            state.attribution_rounds = 0  # 预算耗尽 → 方向舍弃（O1）
            state.root_direction = None
        elif (
            decision.decision == "KEEP_AS_BEST"
            and decision.reason == "revision_secondary_improved_within_noise_band"
            and state.root_direction is not None
        ):
            state.attribution_rounds = 0  # 对策有效 → 方向收敛
            state.root_direction = None
        state.current_experiment_id = decision.experiment_id
        state.last_decision = decision.model_dump(mode="json")
        self.save_state(state)
        return state

    def bind_plan(self, plan: Any) -> ResearchState:
        """Bind a newly created or revised research plan to the legacy state file."""
        state = self.load_state()
        if state.goal_id and state.goal_id != plan.goal_id:
            raise ValueError(f"goal mismatch: state={state.goal_id} != plan={plan.goal_id}")
        state.goal_id = plan.goal_id
        state.plan_id = plan.plan_id
        state.plan_version = plan.version
        state.current_stage_id = plan.current_stage_id
        state.current_direction_id = plan.current_direction_id
        self.save_state(state)
        return state

    def apply_strategic_review(self, review: Any, plan: Any) -> ResearchState:
        """Advance plan references and reset only the strategic-review counter."""
        state = self.bind_plan(plan)
        state.rounds_since_review = 0
        state.last_review_id = review.review_id
        self.save_state(state)
        return state

    def blacklist_matches(self, text: str) -> list[str]:
        """文本与黑名单条目的关键词匹配（planner 拦截用）。"""
        state = self.load_state()
        return [b for b in state.blacklist if b and b in text]

    # ------------------------------------------------------------------ #
    # active_run.json（每步状态转换更新，断点恢复）
    # ------------------------------------------------------------------ #

    def transition(
        self,
        from_state: str,
        to_state: str,
        context: dict | None = None,
    ) -> None:
        """执行状态转换并写入 active_run.json。非法转换抛 ValueError。"""
        if from_state not in _TRANSITIONS:
            raise ValueError(f"未知状态: {from_state}")
        if to_state not in _TRANSITIONS[from_state]:
            raise ValueError(f"非法转换: {from_state} -> {to_state}")
        context = context or {}
        payload = {
            "experiment_id": context.get("experiment_id"),
            "state": to_state,
            "previous_state": from_state,
            "workspace": context.get("workspace"),
            "branch": context.get("branch"),
            "parent_commit": context.get("parent_commit"),
            "worktree_path": context.get("worktree_path"),
            "pid": context.get("pid"),
            "started_at": context.get("started_at") or utcnow_iso(),
            "last_heartbeat": utcnow_iso(),
            "recovery_action": context.get("recovery_action", "ATTACH_OR_MARK_INTERRUPTED"),
        }
        write_json(self.active_run_file, payload)

    def restore(self) -> dict | None:
        """读取 active_run.json；不存在返回 None（IDLE）。"""
        if not self.active_run_file.exists():
            return None
        try:
            return load_json(self.active_run_file)
        except Exception:
            return None

    def update_heartbeat(self) -> None:
        run = self.restore()
        if run is None:
            return
        run["last_heartbeat"] = utcnow_iso()
        write_json(self.active_run_file, run)

    def set_recovery_action(self, action: str) -> None:
        """写入 active_run.json 的 recovery_action（回滚耗尽 → 转人工信号）。无 active_run 则跳过。"""
        run = self.restore()
        if run is None:
            return
        run["recovery_action"] = action
        write_json(self.active_run_file, run)

    def persist_next_experiment(self, next_experiment: dict) -> None:
        """把 REVISION_PACKAGE next_experiment 透传进 active_run.json（M5，PRD §4）。

        回滚调度层在 dispatch_rollback 后调用：撤销 + 记账 + 状态机收尾完成，
        再把决策携带的方向级对策包写回 active_run，供下一轮 FORM_HYPOTHESIS 读取
        （作为 exploratory=true 多变量包继续迭代，不消耗新的归因预算初始化）。

        M3（code-review）：active_run.json 是 watchdog 并发 actor 共享文件，
        read-modify-write 必须原子写（临时文件 + os.replace）——写一半崩溃不得
        截断既有状态/让 restore() 误读为 IDLE。
        """
        run = self.restore()
        if run is None:
            run = {"state": "IDLE", "previous_state": None}
        run["next_experiment"] = next_experiment
        import json as _json

        write_text_atomic(self.active_run_file, _json.dumps(run, ensure_ascii=False, indent=2))

    def read_next_experiment(self) -> dict | None:
        """读取 active_run.json 中透传的 next_experiment（下一轮 FORM_HYPOTHESIS 读取）。"""
        run = self.restore()
        if run is None:
            return None
        return run.get("next_experiment")

    def clear_active_run(self) -> None:
        if self.active_run_file.exists():
            self.active_run_file.unlink()
