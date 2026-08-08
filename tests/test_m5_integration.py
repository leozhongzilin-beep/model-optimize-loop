"""M5 集成：REVISION_PACKAGE 生命周期经 RoundDriver 全链路。

E1 失败（主指标退化 + diagnose OVERFITTING）→ ROLLBACK + REVISION_PACKAGE
→ dispatch_rollback 透传 next_experiment 进 active_run.json
→ E2 读取 next_experiment 继续对策（is_revision + root_direction + attribution_rounds）
→ 3 轮耗尽 → REJECT 舍弃（预算耗尽方向舍弃 O1）。

fake 脚本模拟 train↓ + EPE 退化（信封含 train-loss 曲线 + per-epoch 聚合行），
经 assemble_envelope + diagnose 真实分类为 OVERFITTING（Q18 判定表）。
"""

import subprocess
from pathlib import Path

from domain_adapters.ai_ilt.metric_parser import parse_stdout
from orchestration.diagnosis_engine import diagnose, load_diagnosis_params
from orchestration.evidence import assemble_envelope
from orchestration.schema import ExperimentPlan
from tests.loop_harness import RoundDriver, make_goal, write_fake_train

# 决策 baseline 与诊断 envelope baseline 保持一致（EPE 5.6）：结果 EPE 5.9/6.0/6.1/6.2 均为退化
M5_BASELINE = {"EPE": 5.6, "L2": 42364.0, "PVB": 44715.0}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


# 模拟 train↓ + EPE 退化：train-loss 单调下降；per-epoch 聚合行 EPE 先降后升
# （best 在 epoch3 → learned_before_best 命中；best 后 eval 回升 → OVERFITTING 四证据 AND）。
# 同时满足 M4 diagnosability 契约：每 epoch 聚合行 + best checkpoint 保存。
FAKE_OVERFIT_SCRIPT = '''\
import argparse
import torch

p = argparse.ArgumentParser()
p.add_argument("--epe", type=float, required=True)
p.add_argument("--l2", type=float, default=42364.0)
p.add_argument("--pvb", type=float, default=44715.0)
args = p.parse_args()

best_metrics = {"L2": 0.0, "PVB": 0.0, "EPE": 999.0}
optimizer = torch.optim.Adam([torch.tensor(0.0)])
for epoch in range(1, 6):
    loss = 2.0 - epoch * 0.1  # 单调下降
    print(f"epoch {epoch} loss {loss:.4f}")
    epe = [5.9, 5.7, 5.65, 5.75, 5.9][epoch - 1]  # best 在 epoch3
    print(f"[Epoch {epoch}]: L2 {args.l2:.0f}; PVBand {args.pvb:.0f}; EPE {epe:.2f}")
    if epe < best_metrics["EPE"]:
        best_metrics = {"L2": args.l2, "PVB": args.pvb, "EPE": epe}
        torch.save(best_metrics, "best_model.pt")
    optimizer.step()  # 训练信号（instrumenter _has_training_signal 识别）

print(f"[Initialized]: L2 {args.l2:.0f}; PVBand {args.pvb:.0f}; EPE {args.epe}; "
      f"Runtime: 0.42s; Shots: 10")
'''


def _plan(exp_id, parent, change, *, risk_level="L2"):
    return ExperimentPlan(
        experiment_id=exp_id, parent_run_id=parent, goal_id="GOAL-ILT-001",
        type="HYPERPARAMETER_SEARCH", risk_level=risk_level,
        changes=change, changed_files=["dev/train_fake.py"],
        hypothesis=f"对策：调整 {list(change)[0]}",
    )


def _build_overfit_diagnosis(tmp_framework, tmp_domain, epe: float):
    """跑 fake 脚本 → 信封 → diagnose OVERFITTING（真实分类，不用手搓 Diagnosis）。"""
    write_fake_train(tmp_domain, FAKE_OVERFIT_SCRIPT)
    stdout_path = tmp_framework / "logs" / "m5_envelope.log"
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    from orchestration.registry import Registry
    from orchestration.runner import Runner

    spec = {
        "experiment_id": "EXP-M5-ENV",
        "workspace": str(tmp_domain),
        "entrypoint": "dev/train_fake.py",
        "command_args": ["--epe", str(epe), "--l2", "42364", "--pvb", "44715"],
        "stdout_path": str(stdout_path),
        "stderr_path": str(tmp_framework / "logs" / "m5_envelope.err"),
    }
    from orchestration.schema import RunSpec

    result = Runner(parse_metrics=parse_stdout, registry=Registry(tmp_framework / "registry")).run(
        RunSpec(**spec)
    )
    assert result.status == "COMPLETED", result.status
    parsed = result.metrics or {}
    envelope = assemble_envelope(
        parsed, experiment_id="EXP-M5-ENV", seed=2026, epochs=5,
        final={"EPE": parsed["EPE"], "L2": parsed["L2"], "PVB": parsed["PVB"]},
        best={"EPE": 5.65, "L2": parsed["L2"], "PVB": parsed["PVB"]},  # best checkpoint 指标
    )
    diag = diagnose(
        envelope=envelope, baseline={"EPE": 5.6}, best_metrics=envelope["best"],
        params=load_diagnosis_params(),
    )
    return diag


class TestRevisionPackageLifecycle:
    def test_e1_overfitting_to_e2_revision_then_exhaust_discard(self, tmp_framework, tmp_domain):
        # 领域仓库 git init + baseline（rollback 需要 git 撤销）。
        # fake 训练脚本须在 baseline commit 前落盘（tracked）——否则 dev/train_fake.py 是
        # untracked，回滚时 git checkout 失败 → ROLLBACK_EXHAUSTED（与 M3 集成一致：changed_files 必须可还原）
        write_fake_train(tmp_domain, FAKE_OVERFIT_SCRIPT)
        _git(tmp_domain, "init", "-q")
        _git(tmp_domain, "config", "user.email", "t@t")
        _git(tmp_domain, "config", "user.name", "t")
        _git(tmp_domain, "add", ".")
        _git(tmp_domain, "commit", "-q", "-m", "baseline")

        # 归因闭环需连续 3 轮 ROLLBACK（预算耗尽前不算 no-improvement 终止）；
        # 默认 goal 的 stop_policy.no_improvement_rounds=3 会误终止，放宽到 10
        driver = RoundDriver(tmp_framework, tmp_domain, goal=make_goal(no_improvement_rounds=10))
        # E1：主指标退化（EPE 5.6→5.9）+ OVERFITTING → ROLLBACK + REVISION_PACKAGE
        diag1 = _build_overfit_diagnosis(tmp_framework, tmp_domain, epe=5.9)
        assert diag1.failure_mode == "OVERFITTING", diag1.failure_mode
        e1 = driver.run_one_round(plan=_plan("EXP-E1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 5.9, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=M5_BASELINE, best=None, diagnosis=diag1)
        assert e1.decision.decision == "ROLLBACK"
        assert e1.decision.next_experiment["type"] == "REVISION_PACKAGE"
        assert e1.decision.next_experiment["is_revision"] is True
        assert e1.decision.next_experiment["failure_mode"] == "OVERFITTING"
        # dispatch_rollback 后 next_experiment 透传进 active_run.json（下一轮 FORM_HYPOTHESIS 读取）
        assert driver.sm.read_next_experiment() == e1.decision.next_experiment
        # state_manager 预算：REVISION +1
        assert driver.sm.load_state().attribution_rounds == 1
        assert driver.sm.load_state().root_direction == "overfitting_revision"

        # E2：读取 next_experiment 继续对策（is_revision=True + root_direction + rounds=1）
        nx = driver.sm.read_next_experiment()
        diag2 = _build_overfit_diagnosis(tmp_framework, tmp_domain, epe=6.0)
        e2 = driver.run_one_round(
            plan=_plan("EXP-E2", "EXP-E1", {"lr": 0.0005}),
            scripted_metrics={"EPE": 6.0, "L2": 42364.0, "PVB": 44715.0},
            baseline=M5_BASELINE, best=None,
            diagnosis=diag2,
            attribution_rounds=driver.sm.load_state().attribution_rounds,
            is_revision=nx["is_revision"], root_direction=nx["root_direction"],
        )
        assert e2.decision.decision == "ROLLBACK"
        assert e2.decision.next_experiment["attribution_round"] == 2
        assert driver.sm.load_state().attribution_rounds == 2
        assert driver.sm.read_next_experiment()["root_direction"] == "overfitting_revision"

        # E3：第三轮对策（rounds=2）→ 预算累计到 3
        diag3 = _build_overfit_diagnosis(tmp_framework, tmp_domain, epe=6.1)
        e3 = driver.run_one_round(
            plan=_plan("EXP-E3", "EXP-E2", {"lr": 0.0002}),
            scripted_metrics={"EPE": 6.1, "L2": 42364.0, "PVB": 44715.0},
            baseline=M5_BASELINE, best=None,
            diagnosis=diag3,
            attribution_rounds=driver.sm.load_state().attribution_rounds,
            is_revision=True, root_direction="overfitting_revision",
        )
        assert e3.decision.decision == "ROLLBACK"
        assert driver.sm.load_state().attribution_rounds == 3

        # E4：预算耗尽（rounds=3 ≥ max=3）→ REJECT 舍弃（O1 方向舍弃）+ 归零
        diag4 = _build_overfit_diagnosis(tmp_framework, tmp_domain, epe=6.2)
        e4 = driver.run_one_round(
            plan=_plan("EXP-E4", "EXP-E3", {"lr": 0.0001}),
            scripted_metrics={"EPE": 6.2, "L2": 42364.0, "PVB": 44715.0},
            baseline=M5_BASELINE, best=None,
            diagnosis=diag4,
            attribution_rounds=driver.sm.load_state().attribution_rounds,
            is_revision=True, root_direction="overfitting_revision",
        )
        assert e4.decision.decision == "REJECT"
        assert "attribution_budget_exhausted" in e4.decision.reason
        # 方向舍弃（O1）：预算归零 + root_direction 清空
        state = driver.sm.load_state()
        assert state.attribution_rounds == 0
        assert state.root_direction is None

    def test_seed_noise_confirmation_does_not_consume_budget(self, tmp_framework, tmp_domain):
        """M5 接线完整性：SEED_NOISE（退化在噪声带内）→ RUN_CONFIRMATION，不消耗归因预算。"""
        from orchestration.schema import Diagnosis, Finding

        write_fake_train(tmp_domain, FAKE_OVERFIT_SCRIPT)
        driver = RoundDriver(tmp_framework, tmp_domain)
        diag = Diagnosis(
            experiment_id="EXP-S1", summary="种子噪声", failure_mode="SEED_NOISE",
            findings=[Finding(type="NEGATIVE", claim="退化在噪声带内", evidence=[], confidence=0.9)],
        )
        r1 = driver.run_one_round(plan=_plan("EXP-S1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 10.45, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=M5_BASELINE, best=None, diagnosis=diag)
        assert r1.decision.decision == "RUN_CONFIRMATION"
        assert driver.sm.load_state().attribution_rounds == 0  # 补 seed 不耗归因预算
        assert driver.sm.read_next_experiment() is None  # 不透传 REVISION_PACKAGE
