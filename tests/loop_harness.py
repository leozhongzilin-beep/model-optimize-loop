"""Loop 模拟验证实验的测试侧驱动。

把 preflight→runner(假脚本)→metric_parser→registry→decision_engine→
state_manager→context_builder 封装成可调用单元；agent 推理步骤（Observe/
Diagnose/Plan/Hypothesis）由测试提供 plan 作替身。训练全部由假脚本模拟。
所有写入钉死临时树；assert_framework_untouched 保证真实框架零副作用。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import pytest

from domain_adapters.ai_ilt.metric_parser import parse_stdout
from orchestration.approval_gate import ApprovalGate
from orchestration.change_report import ChangeReport
from orchestration.context_builder import ContextBuilder
from orchestration.decision_engine import evaluate, evaluate_stop
from orchestration.learn import learn
from orchestration.policy_engine import PolicyEngine
from orchestration.preflight import Preflight
from orchestration.registry import Registry
from orchestration.report_channel import ReportChannel
from orchestration.rollback_dispatcher import RollbackDispatcher
from orchestration.runner import Runner
from orchestration.schema import (
    Candidate,
    Decision,
    ExperimentPlan,
    ExperimentRecord,
    ResearchGoal,
    ResearchState,
    RunResult,
    RunSpec,
)
from orchestration.state_manager import StateManager
from orchestration.worktree import WorktreeManager

REPO_ROOT = Path(__file__).resolve().parents[1]

# 真实框架目录 —— 快照监控，保证测试零副作用
WATCHED = [REPO_ROOT / d for d in ("state", "registry", "memory", "logs")]

BASELINE = {"EPE": 10.4, "L2": 42364.0, "PVB": 44715.0}

# 状态机前段：进入本轮 RUN_TRAINING（首轮 IDLE 或上轮 NEXT_LOOP → LOAD_CONTEXT 起步）
FRONT_PATH = [
    ("LOAD_CONTEXT", "VALIDATE_GOAL"),
    ("VALIDATE_GOAL", "SELECT_BASELINE"),
    ("SELECT_BASELINE", "FORM_HYPOTHESIS"),
    ("FORM_HYPOTHESIS", "CREATE_PLAN"),
    ("CREATE_PLAN", "CREATE_WORKSPACE"),
    ("CREATE_WORKSPACE", "APPLY_CHANGES"),
    ("APPLY_CHANGES", "PREFLIGHT_REVIEW"),
    ("PREFLIGHT_REVIEW", "RUN_TRAINING"),
]

# worktree 模式前段：止于 PREFLIGHT_REVIEW；其后 COMMIT_CHANGE → RUN_TRAINING
# 由 run_one_round 显式驱动（先 transition PREFLIGHT_REVIEW→COMMIT_CHANGE 携带 worktree
# 元数据，再 commit_change，再 transition COMMIT_CHANGE→RUN_TRAINING，Spec §10.2）。
FRONT_PATH_WORKTREE = FRONT_PATH[:-1]

# KEEP 类决策：worktree 收尾合并回 main
KEEP_DECISIONS = {"KEEP_AS_BEST", "KEEP_AS_CANDIDATE"}

# 状态机后段：决策收尾 → NEXT_LOOP
BACK_PATH = [
    ("RUN_EVALUATION", "ANALYZE_RESULTS"),
    ("ANALYZE_RESULTS", "POST_RUN_REVIEW"),
    ("POST_RUN_REVIEW", "DECIDE"),
    ("DECIDE", "WRITE_MEMORY"),
    ("WRITE_MEMORY", "UPDATE_STATE"),
    ("UPDATE_STATE", "NEXT_LOOP"),
]

# 假训练脚本：被真实 subprocess 执行，打印 LithoBench 标准评测行
FAKE_TRAIN_SCRIPT = '''\
import argparse

p = argparse.ArgumentParser()
p.add_argument("--epe", type=float, required=True)
p.add_argument("--l2", type=float, default=10000.0)
p.add_argument("--pvb", type=float, default=200.0)
args = p.parse_args()

print(f"[Initialized]: L2 {args.l2:.0f}; PVBand {args.pvb:.0f}; "
      f"EPE {args.epe}; Runtime: 0.42s; Shots: 10")
'''


def make_goal(*, max_iterations: int = 20, no_improvement_rounds: int = 3) -> ResearchGoal:
    """最小 goal 工厂（无 trade_rules / primary_floor，矩阵不涉及）。"""
    return ResearchGoal.model_validate({
        "goal_id": "GOAL-ILT-001",
        "title": "降低 EPE",
        "domain": "ai_ilt",
        "primary_metric": {"name": "EPE", "direction": "minimize", "target": None, "min_improvement": 0.02},
        "secondary_metrics": [
            {"name": "L2", "direction": "minimize", "max_standalone_regress": 0.10},
            {"name": "PVB", "direction": "minimize", "max_standalone_regress": 0.10},
        ],
        "hard_constraints": [
            {"name": "runtime_ms", "max": 30000},
            {"name": "peak_memory_gb", "max": 22},
        ],
        "constraints": {
            "max_iterations": max_iterations,
            "max_gpu_hours": 120,
            "max_single_run_hours": 12,
        },
        "stop_policy": {"no_improvement_rounds": no_improvement_rounds},
    })


def write_fake_train(domain_root: Path, script: str | None = None) -> Path:
    """把假训练脚本写入 domain 仓库 dev/（immutable_paths 允许写 **/dev/**）。

    script 缺省用 FAKE_TRAIN_SCRIPT；M5 归因集成测试可传入带 per-epoch 聚合行 +
    train-loss 曲线的脚本（envelope 组装 + diagnose 所需）。
    """
    p = domain_root / "dev" / "train_fake.py"
    p.write_text(script or FAKE_TRAIN_SCRIPT, encoding="utf-8")
    return p


@dataclass
class RoundOutcome:
    plan: ExperimentPlan
    result: RunResult
    metrics: dict
    decision: Decision
    state: ResearchState
    bundle: str
    stop: str | None = None


class RoundDriver:
    def __init__(self, framework_root: Path, domain_root: Path, goal: ResearchGoal | None = None):
        self.root = Path(framework_root)
        self.domain = Path(domain_root)
        self.goal = goal or make_goal()
        self.sm = StateManager(self.root / "state")
        self.reg = Registry(self.root / "registry")
        self.cb = ContextBuilder(self.root, domain_repo_root=self.domain)
        self.pf = Preflight(self.root, domain_repo_root=self.domain)
        self.wtm: WorktreeManager | None = None
        self.exp_file = self.root / "memory" / "experience.jsonl"
        # M3: 修改报告 + 报告通道（框架根，追加式；assert_framework_untouched 只盯真实框架目录）
        self.change_report = ChangeReport(self.root)
        self.report_chan = ReportChannel(self.root)

    # ------------------------------------------------------------------ #

    def _get_wtm(self) -> WorktreeManager:
        if self.wtm is None:
            self.wtm = WorktreeManager(self.root, domain_repo_root=self.domain)
        return self.wtm

    def _apply_plan_changes(self, worktree: Path, plan: ExperimentPlan) -> None:
        """把 plan.changes 模拟应用到 worktree 内声明的 changed_files（追加标记行）。

        测试侧替身：真实 agent 会对文件做实际编辑；这里在声明文件后追加
        `# loop-change: {changes}` 标记，使 commit_change 有真实 diff 可提交。
        未跟踪产物（checkpoint/log）不在此列 —— 只动 changed_files。
        """
        import json as _json

        marker = f"# loop-change: {_json.dumps(plan.changes, ensure_ascii=False, sort_keys=True)}\n"
        for f in plan.changed_files:
            p = worktree / f
            if p.exists() and p.is_file():
                with p.open("a", encoding="utf-8") as fh:
                    fh.write(marker)

    def _enter_run_training(self, experiment_id: str, *, worktree: bool = False) -> None:
        """从当前状态走到本轮训练前站（首轮 IDLE 或上轮 NEXT_LOOP → 前段路径）。

        worktree=True 止于 PREFLIGHT_REVIEW；inplace 走到底 RUN_TRAINING。
        worktree 的 COMMIT_CHANGE 转换由 run_one_round 显式驱动（携带 git 元数据）。
        """
        run = self.sm.restore()
        cur = run["state"] if run else "IDLE"
        if cur == "IDLE":
            self.sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": experiment_id})
        elif cur == "NEXT_LOOP":
            self.sm.transition("NEXT_LOOP", "LOAD_CONTEXT", {"experiment_id": experiment_id})
        else:
            raise AssertionError(f"无法从 {cur} 进入新一轮")
        path = FRONT_PATH_WORKTREE if worktree else FRONT_PATH
        for f, t in path:
            self.sm.transition(f, t, {"experiment_id": experiment_id})

    def _rebuild_bundle(self, state: ResearchState) -> str:
        md = self.cb.build(goal=self.goal, state=state,
                           recent_experiments=self.reg.recent_experiments(5))
        self.cb.write_bundle(md)
        return md

    def run_one_round(
        self,
        *,
        plan: ExperimentPlan,
        scripted_metrics: dict[str, float],
        baseline: dict[str, float],
        best: dict[str, float] | None = None,
        seed: int = 2026,
        worktree: bool = False,
        diagnosis=None,
        attribution_rounds: int = 0,
        is_revision: bool = False,
        root_direction: str | None = None,
        max_attribution_rounds: int = 3,
    ) -> RoundOutcome:
        # 1. 审批门（L1/HYPERPARAMETER_SEARCH 免审）
        assert ApprovalGate(self.root).check(plan) == "approved"
        # 2. envelope 生效（metric_policy 含主指标）
        env = PolicyEngine(self.root).load(self.goal, risk_level=plan.risk_level)
        assert env.metric_policy["primary"]["name"] == self.goal.primary_metric.name
        # 3. worktree 隔离（Spec §10.2）：建分支+worktree → 应用改动 → 对 worktree 做 preflight
        workspace = self.domain
        wtm = None
        wt = None
        preflight = self.pf
        if worktree:
            wtm = self._get_wtm()
            meta = wtm.create(plan.experiment_id)
            wt = Path(meta["worktree_path"])
            self._apply_plan_changes(wt, plan)
            workspace = wt
            preflight = Preflight(self.root, domain_repo_root=wt)
        # 4. preflight（dev/** 允许写 → 通过）
        report = preflight.run(plan, changed_files=plan.changed_files, config={"seed": seed})
        assert report["approved_to_run"] is True, report
        # 5. 状态机前段 → PREFLIGHT_REVIEW（worktree）/ RUN_TRAINING（inplace）
        self._enter_run_training(plan.experiment_id, worktree=worktree)
        # 6. worktree 模式：PREFLIGHT_REVIEW → COMMIT_CHANGE（携带 git 元数据）
        #    → commit_change（Spec §10.3 消息）→ RUN_TRAINING
        if worktree:
            m = wtm.meta(plan.experiment_id)
            self.sm.transition("PREFLIGHT_REVIEW", "COMMIT_CHANGE", {
                "experiment_id": plan.experiment_id,
                "workspace": m.get("worktree_path"),
                "branch": m.get("branch"),
                "parent_commit": m.get("parent_commit"),
                "worktree_path": m.get("worktree_path"),
            })
            wtm.commit_change(
                plan.experiment_id, plan.changed_files, plan=plan,
                goal=plan.goal_id, hypothesis=plan.hypothesis or "", parent=plan.parent_run_id,
            )
            self.sm.transition("COMMIT_CHANGE", "RUN_TRAINING", {"experiment_id": plan.experiment_id})
        # 6b. M3 修改报告：改动落盘后追加 PENDING_RESULT 条目（原因/预期/改动点）
        self.change_report.record_commit(
            experiment_id=plan.experiment_id, change_type=plan.type,
            reason=plan.hypothesis or plan.type, expected_outcome={},
            changed_files=plan.changed_files, changes=plan.changes,
            hypothesis=plan.hypothesis, parent_run_id=plan.parent_run_id,
        )
        # 7. runner：真实 subprocess 跑假训练脚本，打印脚本化指标（脚本写入本轮 workspace）
        write_fake_train(workspace)
        spec = RunSpec(
            experiment_id=plan.experiment_id,
            workspace=str(workspace),
            entrypoint="dev/train_fake.py",
            command_args=[
                "--epe", str(scripted_metrics["EPE"]),
                "--l2", str(scripted_metrics.get("L2", 10000.0)),
                "--pvb", str(scripted_metrics.get("PVB", 200.0)),
            ],
            stdout_path=str(self.root / "logs" / f"{plan.experiment_id}.stdout.log"),
            stderr_path=str(self.root / "logs" / f"{plan.experiment_id}.stderr.log"),
        )
        result = Runner(parse_metrics=parse_stdout, registry=self.reg).run(spec)
        assert result.status == "COMPLETED", result.status
        for k, v in scripted_metrics.items():
            assert result.metrics.get(k) == v, f"{k}: {result.metrics.get(k)} != {v}"
        # 8. 状态机 RUN_TRAINING → RUN_EVALUATION
        self.sm.transition("RUN_TRAINING", "RUN_EVALUATION", {"experiment_id": plan.experiment_id})
        # 9. registry 记账（worktree 模式记录 branch/commit/workspace + config["git"]）
        git_config: dict = {}
        if worktree and wtm:
            m = wtm.meta(plan.experiment_id)
            git_config = {
                "branch": m.get("branch"), "commit": m.get("commit"),
                "worktree": m.get("worktree_path"), "parent_commit": m.get("parent_commit"),
            }
        self.reg.insert_experiment(ExperimentRecord(
            experiment_id=plan.experiment_id, parent_id=plan.parent_run_id,
            goal_id=plan.goal_id, type=plan.type, status=result.status, seed=seed, single_seed=True,
            branch=git_config.get("branch"), commit=git_config.get("commit"),
            workspace=git_config.get("worktree") if worktree else str(workspace),
            config={"git": git_config} if git_config else {},
        ))
        self.reg.insert_metrics(plan.experiment_id, result.metrics)
        self.reg.insert_resource_usage(plan.experiment_id, runtime_s=result.duration_s)
        # 10. 决策（M5：归因介入参数透传 —— diagnosis/attribution_rounds/is_revision/root_direction）
        decision = evaluate(
            result=result.metrics, baseline=baseline, goal=self.goal,
            experiment_id=plan.experiment_id, best=best,
            single_seed=True, experiment_type=plan.type,
            risk_level=plan.risk_level, run_status=result.status,
            diagnosis=diagnosis, attribution_rounds=attribution_rounds,
            is_revision=is_revision, root_direction=root_direction,
            max_attribution_rounds=max_attribution_rounds,
        )
        self.reg.insert_decision(plan.experiment_id, decision.decision, decision.reason,
                                 decision.evidence, hypothesis_outcome=decision.hypothesis_outcome)
        # 10b. M3 报告回填：决策后更新最新一条 PENDING → RESULT_BACKFILLED + 主指标 delta；
        #      M7 归因回填：diagnosis（failure_mode/root_direction/一行摘要）随结果落库
        self.change_report.backfill_result(
            experiment_id=plan.experiment_id, decision=decision,
            result=result.metrics, baseline=baseline, goal=self.goal,
            diagnosis=diagnosis, root_direction=root_direction,
        )
        self.change_report.write_markdown()  # 人类可读视图保持最新（随时可查看）
        # 10c. M3 报告通道 + M7 归因风险分级：高风险结论入待通知队列（会话唤醒 drain；
        #      REVISION_PACKAGE=low 不停 loop、预算耗尽/证据不足=high 送达用户）
        risk = ReportChannel.risk_level(
            decision.decision, reason=decision.reason,
            is_revision=bool((decision.next_experiment or {}).get("is_revision")),
            failure_mode=diagnosis.failure_mode if diagnosis is not None else None,
        )
        if risk == "high":
            self.report_chan.enqueue(
                level="high", title=f"{decision.decision}: {plan.experiment_id}",
                detail=decision.reason, experiment_id=plan.experiment_id,
                source="decision_engine",
            )
        # 11. learn（M6：归因上下文透传 —— diagnosis/root_direction/attribution_rounds 三字段落库；
        #     普通 REJECT 与 REQUEST_HUMAN_REVIEW 由 learn 内部过滤；预算耗尽 REJECT 记录负面经验）
        learn(
            candidate=Candidate(
                experiment_id=plan.experiment_id, parent_run_id=plan.parent_run_id,
                goal_id=plan.goal_id, type=plan.type, risk_level=plan.risk_level,
                changes=plan.changes, description=plan.hypothesis or "",
            ),
            result=result.metrics, baseline=baseline, decision=decision, goal=self.goal,
            registry=self.reg, experience_file=self.exp_file,
            diagnosis=diagnosis, root_direction=root_direction,
            attribution_rounds=attribution_rounds,
        )
        # 12. UPDATE_STATE（协议 18 步）
        state = self.sm.apply_decision(decision, result.metrics, self.goal,
                                       duration_s=result.duration_s, single_seed=True)
        # 13. 循环级终止判定
        stop = evaluate_stop(
            goal=self.goal, result=result.metrics,
            iterations_used=state.iterations_used,
            gpu_hours_used=state.gpu_hours_used,
            no_improvement_rounds=state.no_improvement_rounds,
        )
        if stop is not None:
            # M3 报告通道：STOP_*（预算耗尽/目标达成）是需用户注意的高风险结论
            self.report_chan.enqueue(
                level="high", title=f"{stop}: {plan.experiment_id}",
                detail=decision.reason, experiment_id=plan.experiment_id,
                source="decision_engine",
            )
            return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                                decision=decision, state=state,
                                bundle=self._rebuild_bundle(state), stop=stop)
        # 14. ROLLBACK 分支（RollbackDispatcher 统一调度 → 撤销+记账+状态机收尾+teardown → IDLE）
        #     M5：REVISION_PACKAGE 生命周期 —— 决策携带的 next_experiment 透传进 active_run.json
        if decision.decision == "ROLLBACK":
            rpt = RollbackDispatcher(self.root, domain_repo_root=self.domain).dispatch_rollback(
                experiment_id=plan.experiment_id, reason=decision.reason, source="decision_engine",
                changed_files=plan.changed_files, next_experiment=decision.next_experiment,
                registry=self.reg, state_manager=self.sm, worktree_manager=self._get_wtm(),
            )
            state = self.sm.load_state()
            # MVP 2: 回滚耗尽 → 暂停 loop 转人工（不再 assert 崩溃，调度层已升级 ROLLBACK_EXHAUSTED）
            if rpt["status"] == "ROLLBACK_EXHAUSTED":
                return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                                    decision=decision, state=state,
                                    bundle=self._rebuild_bundle(state), stop="ROLLBACK_EXHAUSTED")
            assert rpt["status"] in ("ROLLED_BACK", "NOOP"), rpt
            return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                                decision=decision, state=state,
                                bundle=self._rebuild_bundle(state))
        # 15. REJECT 收尾：worktree 丢弃 / in-place 还原 changed_files（工作树无残留，MVP 4）
        if decision.decision == "REJECT":
            if worktree and wtm:
                wtm.rollback(plan.experiment_id)
            else:
                RollbackDispatcher(self.root, domain_repo_root=self.domain).revert_inplace_reject(
                    experiment_id=plan.experiment_id, reason=decision.reason,
                    changed_files=plan.changed_files, registry=self.reg,
                )
        # 15b. KEEP 收尾：worktree 合并回 main
        if worktree and wtm and decision.decision in KEEP_DECISIONS:
            rep = wtm.merge_back(plan.experiment_id, plan.changed_files)
            assert rep["status"] == "MERGED", rep
        # 16. 后段机械路径 → NEXT_LOOP
        for f, t in BACK_PATH:
            self.sm.transition(f, t, {"experiment_id": plan.experiment_id})
        assert self.sm.restore()["state"] == "NEXT_LOOP"
        return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                            decision=decision, state=state,
                            bundle=self._rebuild_bundle(state))


# --------------------------------------------------------------------------- #
# 副作用防护 fixture：真实框架 state/registry/memory/logs 快照逐字节不变
# --------------------------------------------------------------------------- #


def _snapshot(paths: list[Path]) -> dict[str, str]:
    snap: dict[str, str] = {}
    for base in paths:
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                snap[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


@pytest.fixture
def assert_framework_untouched():
    """测试前后对比真实框架目录。任何意外写入 → 断言失败。"""
    before = _snapshot(WATCHED)
    yield
    after = _snapshot(WATCHED)
    changed = sorted(set(before) ^ set(after))
    common = [p for p in set(before) & set(after) if before[p] != after[p]]
    assert before == after, (
        "loop 验证实验污染了真实框架目录！"
        f" 新增/删除: {changed} 内容变化: {common}"
    )
