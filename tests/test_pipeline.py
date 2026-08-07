"""全流程 pipeline 集成测试 (PRD §4.6 单轮 1-19 步 + grill-me learn/rollback)。

无 GPU：用 fake 训练脚本（打印标准评测输出行）串起整条链路：
context_builder → approval_gate → policy_engine → preflight → runner
→ metric_parser → registry → decision_engine → learn / rollback → state_manager。
"""

import subprocess
from pathlib import Path

from domain_adapters.ai_ilt.metric_parser import parse_stdout
from orchestration.approval_gate import ApprovalGate
from orchestration.context_builder import ContextBuilder
from orchestration.decision_engine import evaluate
from orchestration.learn import learn, match_experience
from orchestration.policy_engine import PolicyEngine
from orchestration.preflight import Preflight
from orchestration.registry import Registry
from orchestration.rollback_dispatcher import RollbackDispatcher
from orchestration.runner import Runner
from orchestration.schema import (
    Candidate,
    ExperimentPlan,
    ExperimentRecord,
    ResearchGoal,
    ResearchState,
    RunSpec,
)
from orchestration.state_manager import StateManager

GOAL = {
    "goal_id": "GOAL-ILT-001",
    "title": "降低 EPE",
    "domain": "ai_ilt",
    "primary_metric": {"name": "EPE", "direction": "minimize", "target": 5.0, "min_improvement": 0.02},
    "secondary_metrics": [
        {"name": "L2", "max_standalone_regress": 0.10},
        {"name": "PVB", "max_standalone_regress": 0.05},
    ],
}

BASELINE = {"EPE": 5.6, "L2": 10000.0, "PVB": 200.0}


def fake_train(tmp_domain: Path, epe: float) -> Path:
    p = tmp_domain / "dev" / "train_fake.py"
    p.write_text(
        f"print('[Initialized]: L2 10000; PVBand 200; EPE {epe}; Runtime: 0.42s; Shots: 10')",
        encoding="utf-8",
    )
    return p


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def git_out(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True,
        text=True, encoding="utf-8",
    ).stdout.strip()


class TestKeepBestPipeline:
    def test_full_round_keep_best_and_learn(self, tmp_framework, tmp_domain):
        # --- 1. goal + state ---
        goal = ResearchGoal.model_validate(GOAL)
        sm = StateManager(tmp_framework / "state")
        sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))

        # --- 2. context_builder: 装配 context_bundle ---
        cb = ContextBuilder(tmp_framework, domain_repo_root=tmp_domain)
        md = cb.build(goal=goal, state=sm.load_state())
        assert "GOAL-ILT-001" in md and "Constitution" in md

        # --- 3. 计划 + 候选 ---
        plan = ExperimentPlan(
            experiment_id="EXP-0042", goal_id="GOAL-ILT-001", type="HYPERPARAMETER_SEARCH",
            risk_level="L1", changes={"lr": 0.001}, changed_files=["dev/KAUNetILT.py"],
            hypothesis="提高 LR",
        )
        candidate = Candidate(
            experiment_id="EXP-0042", goal_id="GOAL-ILT-001", type="HYPERPARAMETER_SEARCH",
            risk_level="L1", changes={"lr": 0.001}, description="lr 0.0005 -> 0.001",
        )

        # --- 4-5. 审批门 + envelope ---
        assert ApprovalGate(tmp_framework).check(plan) == "approved"
        env = PolicyEngine(tmp_framework).load(goal, risk_level="L1")
        assert env.metric_policy["primary"]["name"] == "EPE"

        # --- 6. preflight 通过（dev 是允许目录） ---
        pf = Preflight(tmp_framework, domain_repo_root=tmp_domain)
        report = pf.run(plan, changed_files=["dev/KAUNetILT.py"], config={"seed": 2026})
        assert report["approved_to_run"] is True

        # --- 7-8. runner 跑 fake 训练 + metric_parser 解析 ---
        fake_train(tmp_domain, epe=5.3)
        reg = Registry(tmp_framework / "registry")
        spec = RunSpec(
            experiment_id="EXP-0042", workspace=str(tmp_domain), entrypoint="dev/train_fake.py",
            stdout_path=str(tmp_framework / "logs" / "exp0042.stdout.log"),
            stderr_path=str(tmp_framework / "logs" / "exp0042.stderr.log"),
        )
        result = Runner(parse_metrics=parse_stdout, registry=reg).run(spec)
        assert result.status == "COMPLETED"
        assert result.metrics["EPE"] == 5.3

        # --- 9-10. registry 记账 ---
        reg.insert_experiment(ExperimentRecord(
            experiment_id="EXP-0042", goal_id="GOAL-ILT-001", type="HYPERPARAMETER_SEARCH",
            status=result.status, seed=2026, single_seed=True,
        ))
        reg.insert_metrics("EXP-0042", result.metrics)

        # --- 11. decision_engine: 超参单 seed 改善 → KEEP_AS_BEST ---
        d = evaluate(
            result=result.metrics, baseline=BASELINE, goal=goal, experiment_id="EXP-0042",
            single_seed=True, experiment_type="HYPERPARAMETER_SEARCH", run_status=result.status,
        )
        assert d.decision == "KEEP_AS_BEST"

        # --- 12. learn: 记录经验到 memory/experience.jsonl ---
        rec = learn(
            candidate=candidate, result=result.metrics, baseline=BASELINE, decision=d, goal=goal,
            registry=reg, experience_file=tmp_framework / "memory" / "experience.jsonl",
        )
        assert rec is not None and rec["confirmed"] is True

        # --- 13. 状态机收尾：进入下一轮 ---
        sm.transition("POST_RUN_REVIEW", "DECIDE", {"experiment_id": "EXP-0042"})
        sm.transition("DECIDE", "WRITE_MEMORY", {"experiment_id": "EXP-0042"})
        sm.transition("WRITE_MEMORY", "UPDATE_STATE", {"experiment_id": "EXP-0042"})
        sm.transition("UPDATE_STATE", "NEXT_LOOP", {"experiment_id": "EXP-0042"})
        assert sm.restore()["state"] == "NEXT_LOOP"

        # --- 14. 下一轮 context_builder 自动注入该经验 ---
        md2 = cb.build(goal=goal, state=sm.load_state())
        assert "历史经验" in md2 and "HYPERPARAMETER_SEARCH" in md2
        hits = match_experience(metric="EPE", change_type="HYPERPARAMETER_SEARCH",
                                experience_file=tmp_framework / "memory" / "experience.jsonl")
        assert hits and hits[0]["confirmed"] is True


class TestRollbackPipeline:
    def test_full_round_regression_rollback(self, tmp_framework, tmp_domain):
        # git init 域仓库 + baseline commit（rollback 需要 git 撤销）
        git(tmp_domain, "init", "-q")
        git(tmp_domain, "config", "user.email", "t@t")
        git(tmp_domain, "config", "user.name", "t")
        git(tmp_domain, "add", ".")
        git(tmp_domain, "commit", "-q", "-m", "baseline")
        target = tmp_domain / "dev" / "KAUNetILT.py"
        target.write_text("class KAUNetILT:\n    pass\n# changed\n", encoding="utf-8")  # 未提交改动

        goal = ResearchGoal.model_validate(GOAL)
        plan = ExperimentPlan(
            experiment_id="EXP-0043", goal_id="GOAL-ILT-001", type="LOSS_CHANGE",
            risk_level="L2", changes={"loss.weight": 0.1}, changed_files=["dev/KAUNetILT.py"],
            hypothesis="loss 改动",
        )

        # preflight 通过（dev 是允许目录）→ 训练 → 指标恶化
        pf = Preflight(tmp_framework, domain_repo_root=tmp_domain)
        assert pf.run(plan, changed_files=["dev/KAUNetILT.py"], config={"seed": 2026})["approved_to_run"] is True

        fake_train(tmp_domain, epe=6.0)  # 5.6 -> 6.0 = -7.1% ≤ -min 2%
        reg = Registry(tmp_framework / "registry")
        spec = RunSpec(
            experiment_id="EXP-0043", workspace=str(tmp_domain), entrypoint="dev/train_fake.py",
            stdout_path=str(tmp_framework / "logs" / "exp0043.stdout.log"),
            stderr_path=str(tmp_framework / "logs" / "exp0043.stderr.log"),
        )
        result = Runner(parse_metrics=parse_stdout, registry=reg).run(spec)
        assert result.status == "COMPLETED"

        # decision_engine → ROLLBACK（主指标明确恶化）
        d = evaluate(
            result=result.metrics, baseline=BASELINE, goal=goal, experiment_id="EXP-0043",
            experiment_type="LOSS_CHANGE", run_status=result.status,
        )
        assert d.decision == "ROLLBACK"
        assert "regressed" in d.reason

        # M4: learn 记录明显恶化 ROLLBACK 的负面知识（rolled_back=true）
        rec = learn(
            candidate=Candidate(
                experiment_id="EXP-0043", goal_id="GOAL-ILT-001", type="LOSS_CHANGE",
                risk_level="L2", changes={"loss.weight": 0.1}, description="loss 改动",
                hypothesis_block={
                    "observation": "o", "diagnosis": "d", "hypothesis": "h",
                    "change": "loss 改动", "falsification_condition": "f",
                },
            ),
            result=result.metrics, baseline=BASELINE, decision=d, goal=goal, registry=reg,
            experience_file=tmp_framework / "memory" / "experience.jsonl",
        )
        assert rec is not None
        assert rec["rolled_back"] is True
        assert rec["outcome"] == "negative"

        # RollbackDispatcher 调度撤销 dev/KAUNetILT.py 到 baseline（from_state 从 active_run 推断）
        sm = StateManager(tmp_framework / "state")
        sm.transition("RUN_TRAINING", "RUN_EVALUATION", {"experiment_id": "EXP-0043"})
        report = RollbackDispatcher(tmp_framework, domain_repo_root=tmp_domain).dispatch_rollback(
            experiment_id="EXP-0043", reason=d.reason, source="decision_engine",
            changed_files=["dev/KAUNetILT.py"], registry=reg, state_manager=sm,
        )
        assert report["status"] == "ROLLED_BACK"
        reverted = target.read_text(encoding="utf-8")
        assert "class KAUNetILT:" in reverted
        assert "# changed" not in reverted  # 改动已撤销

        # registry + 状态机收尾
        assert reg.decision_history("EXP-0043")[-1]["decision"] == "ROLLBACK"
        assert sm.restore()["state"] == "IDLE"


class TestWorktreePipeline:
    """worktree 隔离管线（Spec §10）：回归→rollback 丢弃；keep→merge 回 main。"""

    def test_worktree_regression_rollback(self, tmp_framework, tmp_domain):
        from tests.loop_harness import BASELINE as LB
        from tests.loop_harness import RoundDriver

        git(tmp_domain, "init", "-q", "-b", "main")
        git(tmp_domain, "config", "user.email", "t@t")
        git(tmp_domain, "config", "user.name", "t")
        git(tmp_domain, "add", ".")
        git(tmp_domain, "commit", "-q", "-m", "baseline")
        plan = ExperimentPlan(
            experiment_id="EXP-0043", goal_id="GOAL-ILT-001", type="HYPERPARAMETER_SEARCH",
            risk_level="L1", changes={"lr": 0.9}, changed_files=["dev/KAUNetILT.py"],
            hypothesis="lr 改动",
        )
        driver = RoundDriver(tmp_framework, tmp_domain)
        out = driver.run_one_round(plan=plan,
                                   scripted_metrics={"EPE": 11.5, "L2": 42364.0, "PVB": 44715.0},
                                   baseline=LB, best=None, worktree=True)
        assert out.decision.decision == "ROLLBACK"
        # worktree 已物理删除 + 分支删除 + main 未触碰
        assert not any("EXP-0043" in w["worktree_path"] for w in driver.wtm.list())
        assert driver.sm.restore()["state"] == "IDLE"
        assert "loop-change" not in (tmp_domain / "dev" / "KAUNetILT.py").read_text(encoding="utf-8")

    def test_worktree_keep_best_merges_to_main(self, tmp_framework, tmp_domain):
        from tests.loop_harness import BASELINE as LB
        from tests.loop_harness import RoundDriver

        git(tmp_domain, "init", "-q", "-b", "main")
        git(tmp_domain, "config", "user.email", "t@t")
        git(tmp_domain, "config", "user.name", "t")
        git(tmp_domain, "add", ".")
        git(tmp_domain, "commit", "-q", "-m", "baseline")
        plan = ExperimentPlan(
            experiment_id="EXP-0044", goal_id="GOAL-ILT-001", type="HYPERPARAMETER_SEARCH",
            risk_level="L1", changes={"lr": 0.001}, changed_files=["dev/KAUNetILT.py"],
            hypothesis="lr 改动",
        )
        driver = RoundDriver(tmp_framework, tmp_domain)
        out = driver.run_one_round(plan=plan,
                                   scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                   baseline=LB, best=None, worktree=True)
        assert out.decision.decision == "KEEP_AS_BEST"
        # worktree 已删 + 分支已删 + 实验改动合并进 main
        assert not any("EXP-0044" in w["worktree_path"] for w in driver.wtm.list())
        assert driver.sm.restore()["state"] == "NEXT_LOOP"
        main_src = (tmp_domain / "dev" / "KAUNetILT.py").read_text(encoding="utf-8")
        assert "loop-change" in main_src
        # registry 记录 commit 指向实验提交，且该提交已在 main 历史中
        rec = driver.reg.get_experiment("EXP-0044")
        assert rec["commit"]
        assert rec["commit"] in git_out(tmp_domain, "log", "--format=%H")
