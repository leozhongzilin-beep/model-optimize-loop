"""M7 集成：CHANGE_REPORT 归因回填 + report_channel 风险分级全链路。

复用 M6 的 fake 训练脚本（train↓ + EPE 退化 → 真实分类 OVERFITTING）跑通 E1→E4（预算耗尽舍弃）：

- E1 ROLLBACK + REVISION_PACKAGE → CHANGE_REPORT 回填 diagnosis（failure_mode/root_direction/一行归因摘要）；
  风险分级 REVISION=low → 不入待通知队列
- E4 预算耗尽 REJECT → CHANGE_REPORT 回填 failure_mode；风险分级耗尽=high → 入待通知队列
- CHANGE_REPORT.md 人类可读视图渲染归因行

验证 "归因结论可追溯、高风险送达"（M7 outcome / Q15）。
"""

from orchestration.change_report import ChangeReport
from orchestration.decision_engine import ATTRIBUTION_EXHAUSTED_REASON
from orchestration.report_channel import ReportChannel
from tests.loop_harness import RoundDriver, make_goal, write_fake_train
from tests.test_m5_integration import (
    FAKE_OVERFIT_SCRIPT,
    M5_BASELINE,
    _build_overfit_diagnosis,
    _git,
    _plan,
)


def _run_exhaust_loop(tmp_framework, tmp_domain) -> RoundDriver:
    """E1(OVERFITTING,5.9) → E2(6.0) → E3(6.1) → E4(6.2,预算耗尽 REJECT)。"""
    write_fake_train(tmp_domain, FAKE_OVERFIT_SCRIPT)
    _git(tmp_domain, "init", "-q")
    _git(tmp_domain, "config", "user.email", "t@t")
    _git(tmp_domain, "config", "user.name", "t")
    _git(tmp_domain, "add", ".")
    _git(tmp_domain, "commit", "-q", "-m", "baseline")

    driver = RoundDriver(tmp_framework, tmp_domain, goal=make_goal(no_improvement_rounds=10))
    rounds = [(5.9, None), (6.0, None), (6.1, None), (6.2, "EXP-E3")]
    for i, (epe, parent) in enumerate(rounds, 1):
        diag = _build_overfit_diagnosis(tmp_framework, tmp_domain, epe=epe)
        assert diag.failure_mode == "OVERFITTING", diag.failure_mode
        state = driver.sm.load_state()
        out = driver.run_one_round(
            plan=_plan(f"EXP-E{i}", parent, {"lr": 0.001 / i}),
            scripted_metrics={"EPE": epe, "L2": 42364.0, "PVB": 44715.0},
            baseline=M5_BASELINE, best=None, diagnosis=diag,
            attribution_rounds=state.attribution_rounds,
            is_revision=True, root_direction="overfitting_revision",
        )
        if i < 4:
            assert out.decision.decision == "ROLLBACK"
        else:
            assert out.decision.decision == "REJECT"
            assert out.decision.reason == ATTRIBUTION_EXHAUSTED_REASON
    return driver


class TestM7Presentation:
    def test_change_report_backfills_diagnosis(self, tmp_framework, tmp_domain):
        _run_exhaust_loop(tmp_framework, tmp_domain)  # 副作用驱动：跑通 E1→E4，队列/报告落盘
        cr = ChangeReport(tmp_framework)
        entries = cr.load()
        # E1: ROLLBACK + REVISION_PACKAGE → 归因回填（failure_mode/root_direction/一行摘要）
        e1 = [e for e in entries if e["experiment_id"] == "EXP-E1"][0]
        assert e1["status"] == "RESULT_BACKFILLED"
        res = e1["result"]
        assert res["failure_mode"] == "OVERFITTING"
        assert res["root_direction"] == "overfitting_revision"
        assert res["attribution_summary"] is not None
        assert "OVERFITTING" in res["attribution_summary"]
        # E4: 预算耗尽 → 归因字段仍回填（failure_mode 主键不丢）
        e4 = [e for e in entries if e["experiment_id"] == "EXP-E4"][0]
        assert e4["result"]["reason"] == ATTRIBUTION_EXHAUSTED_REASON
        assert e4["result"]["failure_mode"] == "OVERFITTING"
        assert e4["result"]["root_direction"] == "overfitting_revision"

    def test_risk_grading_revision_low_exhaustion_high(self, tmp_framework, tmp_domain):
        _run_exhaust_loop(tmp_framework, tmp_domain)  # 副作用驱动：E1–E3 revision 低风险、E4 耗尽高风险
        chan = ReportChannel(tmp_framework)
        pending = chan.pending()
        # E1–E3 是 ROLLBACK + REVISION_PACKAGE（is_revision）→ low，不入高队列
        assert not any(n["experiment_id"] in {"EXP-E1", "EXP-E2", "EXP-E3"} for n in pending)
        # E4 预算耗尽 → high，入待通知队列（高风险送达）
        e4_high = [n for n in pending if n["experiment_id"] == "EXP-E4"]
        assert len(e4_high) == 1
        assert e4_high[0]["level"] == "high"
        # 方向舍弃结论可追溯：通知 detail 带耗尽 reason
        assert ATTRIBUTION_EXHAUSTED_REASON in e4_high[0]["detail"]

    def test_markdown_renders_attribution_line(self, tmp_framework, tmp_domain):
        _run_exhaust_loop(tmp_framework, tmp_domain)  # 副作用驱动：CHANGE_REPORT.md 渲染归因行
        cr = ChangeReport(tmp_framework)
        text = cr.write_markdown().read_text(encoding="utf-8")
        assert "归因:" in text
        assert "OVERFITTING" in text
        assert "overfitting_revision" in text
        assert ATTRIBUTION_EXHAUSTED_REASON in text  # 耗尽 reason 也可读
