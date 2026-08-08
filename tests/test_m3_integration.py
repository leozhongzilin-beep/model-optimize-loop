"""M3 集成：修改报告 + 报告通道经 RoundDriver 全链路接线 (PRD scope 7-10)。

验证 wiring 三个触点：改动落盘后 record_commit → 决策后 backfill_result + CHANGE_REPORT.md
渲染 → 高风险结论 enqueue 待通知（低风险不打扰队列）。全部落在 tmp 树。
"""

import json
import subprocess
from pathlib import Path

from orchestration.schema import ExperimentPlan
from tests.loop_harness import BASELINE, RoundDriver, write_fake_train


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _plan(exp_id, parent, change):
    return ExperimentPlan(
        experiment_id=exp_id, parent_run_id=parent, goal_id="GOAL-ILT-001",
        type="HYPERPARAMETER_SEARCH", risk_level="L1",
        changes=change, changed_files=["dev/KAUNetILT.py"],
        hypothesis=f"调整 {list(change)[0]}",
    )


class TestChangeReportWired:
    def test_rollback_round_report_backfilled_and_high_risk_enqueued(
            self, tmp_framework, tmp_domain, monkeypatch):
        # 领域仓库 git init + baseline（rollback 路径需要 git 撤销）+ 未提交改动
        _git(tmp_domain, "init", "-q")
        _git(tmp_domain, "config", "user.email", "t@t")
        _git(tmp_domain, "config", "user.name", "t")
        _git(tmp_domain, "add", ".")
        _git(tmp_domain, "commit", "-q", "-m", "baseline")
        target = tmp_domain / "dev" / "KAUNetILT.py"
        target.write_text("class KAUNetILT:\n    pass\n# changed\n", encoding="utf-8")
        write_fake_train(tmp_domain)

        driver = RoundDriver(tmp_framework, tmp_domain)
        r1 = driver.run_one_round(plan=_plan("EXP-R1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r1.decision.decision == "KEEP_AS_BEST"
        r2 = driver.run_one_round(plan=_plan("EXP-R2", "EXP-R1", {"lr": 0.9}),
                                  scripted_metrics={"EPE": 11.0, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r2.decision.decision == "ROLLBACK"

        # 修改报告：EXP-R2 条目已回填（decision/reason/delta_rel），历史条目保留（追加式）
        entries = driver.change_report.load()
        assert [e["experiment_id"] for e in entries] == ["EXP-R1", "EXP-R2"]
        exp = [e for e in entries if e["experiment_id"] == "EXP-R2"]
        assert len(exp) == 1
        assert exp[0]["status"] == "RESULT_BACKFILLED"
        assert exp[0]["result"]["decision"] == "ROLLBACK"
        assert exp[0]["result"]["delta_rel"] < 0
        # CHANGE_REPORT.md 人类可读视图已生成（随时可查看）
        assert (tmp_framework / "CHANGE_REPORT.md").exists()
        md = (tmp_framework / "CHANGE_REPORT.md").read_text(encoding="utf-8")
        assert "EXP-R2" in md and "ROLLBACK" in md

        # 报告通道：高风险 ROLLBACK 入队待通知（会话唤醒 drain 处理）
        pending = driver.report_chan.pending()
        assert len(pending) == 1
        assert pending[0]["level"] == "high"
        assert pending[0]["experiment_id"] == "EXP-R2"
        assert "ROLLBACK" in pending[0]["title"]
        # CLI drain 可交付并归档
        import orchestration.report_channel as rc
        from orchestration.report_channel import main as rc_main

        # 经 monkeypatch（自动回滚）注入队列路径，不裸改模块级 default_queue_file——
        # 裸赋值会在本进程泄漏到后续测试（M7 暴露：后置 ReportChannel 实例全部读错队列文件）。
        monkeypatch.setattr(rc, "default_queue_file",
                            lambda root=None: tmp_framework / "state" / "pending_notifications.json")
        assert rc_main(["--drain"]) == 0
        assert driver.report_chan.pending() == []
        # 已交付条目保留在队列文件归档（可追溯审计）
        queue_file = tmp_framework / "state" / "pending_notifications.json"
        data = json.loads(queue_file.read_text(encoding="utf-8"))
        assert all(item["status"] == "delivered" for item in data["items"])

    def test_keep_round_low_risk_not_enqueued_report_backfilled(self, tmp_framework, tmp_domain):
        write_fake_train(tmp_domain)
        driver = RoundDriver(tmp_framework, tmp_domain)
        r1 = driver.run_one_round(plan=_plan("EXP-R1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r1.decision.decision == "KEEP_AS_BEST"
        # 低风险结论不打扰通知队列（打印会话输出即可）
        assert driver.report_chan.pending() == []
        # 报告已回填，主指标相对变化为正
        exp = [e for e in driver.change_report.load() if e["experiment_id"] == "EXP-R1"]
        assert exp[0]["status"] == "RESULT_BACKFILLED"
        assert exp[0]["result"]["decision"] == "KEEP_AS_BEST"
        assert exp[0]["result"]["delta_rel"] > 0
