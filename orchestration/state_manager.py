"""M7: state_manager — 状态机 + research_state.json / active_run.json (PRD §4.3 M7, Spec §8)。

状态机: IDLE→LOAD_CONTEXT→VALIDATE_GOAL→SELECT_BASELINE→FORM_HYPOTHESIS→CREATE_PLAN→
CREATE_WORKSPACE→APPLY_CHANGES→PREFLIGHT_REVIEW→RUN_TRAINING→RUN_EVALUATION→ANALYZE_RESULTS→
POST_RUN_REVIEW→DECIDE→WRITE_MEMORY→UPDATE_STATE→IDLE/NEXT_LOOP。
非法转换拒绝。系统重启后按 active_run.json 恢复。
"""

from __future__ import annotations

from pathlib import Path

from orchestration._common import load_json, write_json
from orchestration.schema import ResearchState, utcnow_iso

ALL_STATES = [
    "IDLE", "LOAD_CONTEXT", "VALIDATE_GOAL", "SELECT_BASELINE", "FORM_HYPOTHESIS",
    "CREATE_PLAN", "CREATE_WORKSPACE", "APPLY_CHANGES", "PREFLIGHT_REVIEW",
    "RUN_TRAINING", "DIAGNOSE_FAILURE", "RUN_EVALUATION", "ANALYZE_RESULTS",
    "POST_RUN_REVIEW", "DECIDE", "WRITE_MEMORY", "UPDATE_STATE", "ROLLBACK", "NEXT_LOOP",
]

_TRANSITIONS: dict[str, list[str]] = {
    "IDLE": ["LOAD_CONTEXT", "NEXT_LOOP"],
    "LOAD_CONTEXT": ["VALIDATE_GOAL"],
    "VALIDATE_GOAL": ["SELECT_BASELINE", "IDLE"],
    "SELECT_BASELINE": ["FORM_HYPOTHESIS", "IDLE"],
    "FORM_HYPOTHESIS": ["CREATE_PLAN", "IDLE"],
    "CREATE_PLAN": ["CREATE_WORKSPACE", "IDLE"],
    "CREATE_WORKSPACE": ["APPLY_CHANGES", "ROLLBACK"],
    "APPLY_CHANGES": ["PREFLIGHT_REVIEW", "ROLLBACK"],
    "PREFLIGHT_REVIEW": ["RUN_TRAINING", "CREATE_PLAN", "ROLLBACK"],
    "RUN_TRAINING": ["RUN_EVALUATION", "DIAGNOSE_FAILURE", "ROLLBACK"],
    "DIAGNOSE_FAILURE": ["APPLY_CHANGES", "DECIDE", "ROLLBACK"],
    "RUN_EVALUATION": ["ANALYZE_RESULTS", "ROLLBACK"],
    "ANALYZE_RESULTS": ["POST_RUN_REVIEW"],
    "POST_RUN_REVIEW": ["DECIDE", "ROLLBACK"],
    "DECIDE": ["WRITE_MEMORY", "IDLE", "NEXT_LOOP"],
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

    def clear_active_run(self) -> None:
        if self.active_run_file.exists():
            self.active_run_file.unlink()
