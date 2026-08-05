"""Loop 模拟验证实验的测试侧驱动。

把 preflight→runner(假脚本)→metric_parser→registry→decision_engine→
state_manager→context_builder 封装成可调用单元；agent 推理步骤（Observe/
Diagnose/Plan/Hypothesis）由测试提供 plan 作替身。训练全部由假脚本模拟。
所有写入钉死临时树；assert_framework_untouched 保证真实框架零副作用。
"""

from __future__ import annotations

import hashlib
import pytest
from dataclasses import dataclass
from pathlib import Path

from domain_adapters.ai_ilt.metric_parser import parse_stdout
from orchestration.approval_gate import ApprovalGate
from orchestration.context_builder import ContextBuilder
from orchestration.decision_engine import evaluate, evaluate_stop
from orchestration.learn import learn
from orchestration.policy_engine import PolicyEngine
from orchestration.preflight import Preflight
from orchestration.registry import Registry
from orchestration.rollback import RollbackExecutor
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


def write_fake_train(domain_root: Path) -> Path:
    """把假训练脚本写入 domain 仓库 dev/（immutable_paths 允许写 **/dev/**）。"""
    p = domain_root / "dev" / "train_fake.py"
    p.write_text(FAKE_TRAIN_SCRIPT, encoding="utf-8")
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
        self.exp_file = self.root / "memory" / "experience.jsonl"

    # ------------------------------------------------------------------ #

    def _enter_run_training(self, experiment_id: str) -> None:
        """从当前状态走到 RUN_TRAINING（首轮 IDLE 或上轮 NEXT_LOOP → 前段路径）。"""
        run = self.sm.restore()
        cur = run["state"] if run else "IDLE"
        if cur == "IDLE":
            self.sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": experiment_id})
        elif cur == "NEXT_LOOP":
            self.sm.transition("NEXT_LOOP", "LOAD_CONTEXT", {"experiment_id": experiment_id})
        else:
            raise AssertionError(f"无法从 {cur} 进入新一轮")
        for f, t in FRONT_PATH:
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
    ) -> RoundOutcome:
        # 1. 审批门（L1/HYPERPARAMETER_SEARCH 免审）
        assert ApprovalGate(self.root).check(plan) == "approved"
        # 2. envelope 生效（metric_policy 含主指标）
        env = PolicyEngine(self.root).load(self.goal, risk_level=plan.risk_level)
        assert env.metric_policy["primary"]["name"] == self.goal.primary_metric.name
        # 3. preflight（dev/** 允许写 → 通过）
        report = self.pf.run(plan, changed_files=plan.changed_files, config={"seed": seed})
        assert report["approved_to_run"] is True, report
        # 4. 状态机前段 → RUN_TRAINING
        self._enter_run_training(plan.experiment_id)
        # 5. runner：真实 subprocess 跑假训练脚本，打印脚本化指标
        spec = RunSpec(
            experiment_id=plan.experiment_id,
            workspace=str(self.domain),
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
        # 6. 状态机 RUN_TRAINING → RUN_EVALUATION
        self.sm.transition("RUN_TRAINING", "RUN_EVALUATION", {"experiment_id": plan.experiment_id})
        # 7. registry 记账
        self.reg.insert_experiment(ExperimentRecord(
            experiment_id=plan.experiment_id, parent_id=plan.parent_run_id,
            goal_id=plan.goal_id, type=plan.type, status=result.status, seed=seed, single_seed=True,
        ))
        self.reg.insert_metrics(plan.experiment_id, result.metrics)
        self.reg.insert_resource_usage(plan.experiment_id, runtime_s=result.duration_s)
        # 8. 决策
        decision = evaluate(
            result=result.metrics, baseline=baseline, goal=self.goal,
            experiment_id=plan.experiment_id, best=best,
            single_seed=True, experiment_type=plan.type,
            risk_level=plan.risk_level, run_status=result.status,
        )
        self.reg.insert_decision(plan.experiment_id, decision.decision, decision.reason,
                                 decision.evidence, hypothesis_outcome=decision.hypothesis_outcome)
        # 9. learn（REJECT/ROLLBACK 由 learn 内部过滤，不记录）
        learn(
            candidate=Candidate(
                experiment_id=plan.experiment_id, parent_run_id=plan.parent_run_id,
                goal_id=plan.goal_id, type=plan.type, risk_level=plan.risk_level,
                changes=plan.changes, description=plan.hypothesis or "",
            ),
            result=result.metrics, baseline=baseline, decision=decision, goal=self.goal,
            registry=self.reg, experience_file=self.exp_file,
        )
        # 10. UPDATE_STATE（协议 18 步）
        state = self.sm.apply_decision(decision, result.metrics, self.goal,
                                       duration_s=result.duration_s, single_seed=True)
        # 11. 循环级终止判定
        stop = evaluate_stop(
            goal=self.goal, result=result.metrics,
            iterations_used=state.iterations_used,
            gpu_hours_used=state.gpu_hours_used,
            no_improvement_rounds=state.no_improvement_rounds,
        )
        if stop is not None:
            return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                                decision=decision, state=state,
                                bundle=self._rebuild_bundle(state), stop=stop)
        # 12. ROLLBACK 分支（RollbackExecutor 自管状态机 → IDLE）
        if decision.decision == "ROLLBACK":
            rpt = RollbackExecutor(self.root, domain_repo_root=self.domain).execute(
                experiment_id=plan.experiment_id, reason=decision.reason, mode="inplace",
                changed_files=plan.changed_files, registry=self.reg, state_manager=self.sm,
                from_state="RUN_EVALUATION",
            )
            assert rpt["status"] == "ROLLED_BACK", rpt
            state = self.sm.load_state()
            return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                                decision=decision, state=state,
                                bundle=self._rebuild_bundle(state))
        # 13. 后段机械路径 → NEXT_LOOP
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
