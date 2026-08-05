"""Loop 模拟验证：两轮循环 + 路径矩阵。训练全部由假脚本模拟，逐环节断言。"""

from orchestration.registry import Registry
from orchestration.runner import Runner
from orchestration.schema import ExperimentPlan, RunSpec
from domain_adapters.ai_ilt.metric_parser import parse_stdout
from tests.loop_harness import BASELINE, RoundDriver, assert_framework_untouched, write_fake_train


def test_fake_train_parses_metrics(tmp_framework, tmp_domain):
    """假脚本被真实 subprocess 执行 → parse_stdout 解析出脚本化指标。"""
    write_fake_train(tmp_domain)
    reg = Registry(tmp_framework / "registry")
    spec = RunSpec(
        experiment_id="EXP-SMOKE", workspace=str(tmp_domain), entrypoint="dev/train_fake.py",
        command_args=["--epe", "9.8", "--l2", "42364", "--pvb", "44715"],
        stdout_path=str(tmp_framework / "logs" / "smoke.stdout.log"),
        stderr_path=str(tmp_framework / "logs" / "smoke.stderr.log"),
    )
    result = Runner(parse_metrics=parse_stdout, registry=reg).run(spec)
    assert result.status == "COMPLETED"
    assert result.metrics["EPE"] == 9.8
    assert result.metrics["L2"] == 42364.0
    assert result.metrics["PVB"] == 44715.0
    assert result.metrics["runtime_s"] == 0.42


def _plan(exp_id, parent, change):
    return ExperimentPlan(
        experiment_id=exp_id, parent_run_id=parent, goal_id="GOAL-ILT-001",
        type="HYPERPARAMETER_SEARCH", risk_level="L1",
        changes=change, changed_files=["dev/KAUNetILT.py"],
        hypothesis=f"调整 {list(change)[0]}",
    )


class TestTwoRoundKeepBestCycle:
    def test_two_rounds_keep_best_then_cycle(self, tmp_framework, tmp_domain, assert_framework_untouched):
        write_fake_train(tmp_domain)
        driver = RoundDriver(tmp_framework, tmp_domain)
        # 第 1 轮：EPE 10.4 -> 9.8（rel +5.8% >= 2%）→ KEEP_AS_BEST
        r1 = driver.run_one_round(plan=_plan("EXP-R1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r1.decision.decision == "KEEP_AS_BEST"
        assert r1.state.best_run is not None and r1.state.best_run.experiment_id == "EXP-R1"
        assert r1.state.iterations_used == 1
        assert driver.sm.restore()["state"] == "NEXT_LOOP"
        assert "EXP-R1" in r1.bundle
        # 第 2 轮：EPE 9.8 -> 9.5（rel +3.1% >= 2%）→ KEEP_AS_BEST，顶掉 round1
        r2 = driver.run_one_round(plan=_plan("EXP-R2", "EXP-R1", {"lr": 0.002}),
                                  scripted_metrics={"EPE": 9.5, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=r1.metrics, best=r1.metrics)
        assert r2.decision.decision == "KEEP_AS_BEST"
        assert r2.state.best_run.experiment_id == "EXP-R2"
        assert r2.state.iterations_used == 2
        assert r2.stop is None
        assert driver.sm.restore()["state"] == "NEXT_LOOP"
        assert "EXP-R2" in r2.bundle
        # 第 3 轮 LOAD_CONTEXT 启动（循环跑通）
        driver.sm.transition("NEXT_LOOP", "LOAD_CONTEXT", {"experiment_id": None})
        assert driver.sm.restore()["state"] == "LOAD_CONTEXT"
        # 审计链完整：2 实验 / 2 决策 / events 含 2 条 runner
        assert driver.reg.get_experiment("EXP-R1")["status"] == "COMPLETED"
        assert len(driver.reg.decision_history("EXP-R2")) == 1
        events = (tmp_framework / "registry" / "events.jsonl").read_text(encoding="utf-8")
        assert events.count('"role": "runner"') == 2


class TestRejectPath:
    def test_round2_no_improvement_reject_then_cycle(self, tmp_framework, tmp_domain, assert_framework_untouched):
        write_fake_train(tmp_domain)
        driver = RoundDriver(tmp_framework, tmp_domain)
        r1 = driver.run_one_round(plan=_plan("EXP-R1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r1.decision.decision == "KEEP_AS_BEST"
        # 第 2 轮：EPE 9.8 -> 9.9（rel -1.0%，> -2% 不明确恶化）→ REJECT
        r2 = driver.run_one_round(plan=_plan("EXP-R2", "EXP-R1", {"lr": 0.003}),
                                  scripted_metrics={"EPE": 9.9, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=r1.metrics, best=r1.metrics)
        assert r2.decision.decision == "REJECT"
        assert r2.decision.reason == "no_improvement_or_trade"
        assert r2.state.no_improvement_rounds == 1
        assert r2.state.best_run.experiment_id == "EXP-R1"   # best 保持 round1
        assert driver.sm.restore()["state"] == "NEXT_LOOP"
        # 第 3 轮仍启动
        driver.sm.transition("NEXT_LOOP", "LOAD_CONTEXT", {"experiment_id": None})
        assert driver.sm.restore()["state"] == "LOAD_CONTEXT"
