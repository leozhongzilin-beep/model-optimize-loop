"""M3 报告通道测试：待通知队列 + 高风险/低风险分级 + drain 交付 (PRD scope 9/10)。

Option A 定案：无 Python 侧推送基建（out of scope），队列落地 state/pending_notifications.json；
agent 会话唤醒时 drain() 取走待通知——高风险结论打印供转发桌面/手机通知，低风险打印会话输出；
接受无会话盲区（"下次会话呈现"兜底，mark_delivered 幂等不丢记录）。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from orchestration.decision_engine import ATTRIBUTION_EXHAUSTED_REASON
from orchestration.report_channel import ReportChannel


def chan(root) -> ReportChannel:
    return ReportChannel(root, queue_file=root / "pending_notifications.json")


class TestEnqueue:
    def test_enqueue_appends_pending(self, tmp_path):
        c = chan(tmp_path)
        n = c.enqueue(level="low", title="round complete", detail="EPE 9.8",
                      experiment_id="EXP-R1", source="decision_engine")
        assert n["level"] == "low"
        assert n["title"] == "round complete"
        assert n["detail"] == "EPE 9.8"
        assert n["experiment_id"] == "EXP-R1"
        assert n["source"] == "decision_engine"
        assert n["status"] == "pending"
        assert n["id"]
        assert [p["id"] for p in c.pending()] == [n["id"]]

    def test_enqueue_persists_to_queue_file(self, tmp_path):
        c = chan(tmp_path)
        c.enqueue(level="high", title="ROLLBACK", detail="EPE regressed", experiment_id="EXP-R2")
        assert (tmp_path / "pending_notifications.json").exists()
        data = json.loads((tmp_path / "pending_notifications.json").read_text(encoding="utf-8"))
        assert data["items"][0]["title"] == "ROLLBACK"
        assert data["items"][0]["level"] == "high"

    def test_fifo_order_preserved(self, tmp_path):
        c = chan(tmp_path)
        a = c.enqueue(level="low", title="a", detail="", experiment_id="E1")
        b = c.enqueue(level="low", title="b", detail="", experiment_id="E2")
        assert [p["id"] for p in c.pending()] == [a["id"], b["id"]]


class TestRiskLevel:
    def test_high_risk_decision_mapping(self):
        for dec in ("ROLLBACK", "ROLLBACK_EXHAUSTED", "REQUEST_HUMAN_REVIEW",
                    "STOP_BUDGET_EXHAUSTED", "STOP_INVALID_CONTRACT"):
            assert ReportChannel.risk_level(dec) == "high", dec

    def test_low_risk_decision_mapping(self):
        for dec in ("KEEP_AS_BEST", "KEEP_AS_CANDIDATE", "REJECT", "RUN_CONFIRMATION"):
            assert ReportChannel.risk_level(dec) == "low", dec


class TestRiskLevelAttribution:
    """M7（Q15）：归因风险分级 —— REVISION_PACKAGE=low、预算耗尽/证据不足=high。"""

    def test_revision_rollback_is_low(self):
        # REVISION_PACKAGE 复用 ROLLBACK 决策（is_revision 标识）→ L2 自动放行、不停 loop
        assert ReportChannel.risk_level("ROLLBACK", is_revision=True) == "low"

    def test_plain_rollback_stays_high(self):
        # 非 revision 的方向回滚（UNKNOWN 无对策包）仍高风险
        assert ReportChannel.risk_level("ROLLBACK") == "high"
        assert ReportChannel.risk_level("ROLLBACK", is_revision=False) == "high"

    def test_budget_exhaustion_reject_is_high(self):
        # 预算耗尽 → O1 方向舍弃 → 高风险送达
        assert ReportChannel.risk_level("REJECT", reason=ATTRIBUTION_EXHAUSTED_REASON) == "high"

    def test_plain_reject_stays_low(self):
        assert ReportChannel.risk_level("REJECT") == "low"
        assert ReportChannel.risk_level("REJECT", reason="no_improvement_or_trade") == "low"

    def test_insufficient_evidence_high_even_on_accept_decision(self):
        # 证据不足（无法归因）即使碰巧落在非高风险决策上也按 high 送达（Q15 防御）
        assert ReportChannel.risk_level("KEEP_AS_BEST", failure_mode="INSUFFICIENT_EVIDENCE") == "high"
        assert ReportChannel.risk_level("REJECT", failure_mode="INSUFFICIENT_EVIDENCE") == "high"
        # 防御优先于 REVISION 降级：证据不足的 revision 决策仍按 high（当前决策空间不可达，
        # 但公共 API 组合语义自洽——证据不足不静默放行）
        assert ReportChannel.risk_level("ROLLBACK", is_revision=True,
                                        failure_mode="INSUFFICIENT_EVIDENCE") == "high"


class TestDeliver:
    def test_mark_delivered_removes_from_pending_keeps_archive(self, tmp_path):
        c = chan(tmp_path)
        a = c.enqueue(level="low", title="a", detail="", experiment_id="E1")
        b = c.enqueue(level="high", title="b", detail="", experiment_id="E2")
        assert c.mark_delivered([a["id"]]) == 1
        assert [p["id"] for p in c.pending()] == [b["id"]]
        # 已交付条目仍保留在归档（可追溯审计）
        data = json.loads((tmp_path / "pending_notifications.json").read_text(encoding="utf-8"))
        assert data["items"][0]["status"] == "delivered"

    def test_mark_delivered_idempotent_unknown_ids(self, tmp_path):
        c = chan(tmp_path)
        a = c.enqueue(level="low", title="a", detail="", experiment_id="E1")
        assert c.mark_delivered([a["id"]]) == 1
        assert c.mark_delivered([a["id"]]) == 0  # 已交付不再计
        assert c.mark_delivered(["nope"]) == 0

    def test_drain_returns_all_pending_without_auto_delivery(self, tmp_path):
        c = chan(tmp_path)
        a = c.enqueue(level="low", title="a", detail="", experiment_id="E1")
        b = c.enqueue(level="high", title="b", detail="", experiment_id="E2")
        out = c.drain()
        assert [n["id"] for n in out] == [a["id"], b["id"]]
        # drain 不自动交付——交付责任在调用方（会话唤醒处理：打印/推送成功后 mark_delivered）
        assert len(c.pending()) == 2


class TestCli:
    def test_cli_drain_prints_high_and_low_then_delivers(self, tmp_path, capsys, monkeypatch):
        c = chan(tmp_path)
        c.enqueue(level="high", title="ROLLBACK", detail="EPE 9.8 -> 11.0", experiment_id="EXP-R2")
        c.enqueue(level="low", title="KEEP_AS_BEST", detail="EPE 9.8", experiment_id="EXP-R1")
        monkeypatch.setattr("orchestration.report_channel.default_queue_file",
                            lambda root=None: tmp_path / "pending_notifications.json")
        from orchestration.report_channel import main

        rc = main(["--drain"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "ROLLBACK" in out
        assert "KEEP_AS_BEST" in out
        # 会话唤醒处理：打印即交付，队列清空；归档保留可追溯
        assert c.pending() == []
        data = json.loads((tmp_path / "pending_notifications.json").read_text(encoding="utf-8"))
        assert all(item["status"] == "delivered" for item in data["items"])

    def test_cli_no_pending_prints_none(self, tmp_path, capsys, monkeypatch):
        monkeypatch.setattr("orchestration.report_channel.default_queue_file",
                            lambda root=None: tmp_path / "pending_notifications.json")
        from orchestration.report_channel import main

        rc = main(["--drain"])
        assert rc == 0
        assert "无待通知" in capsys.readouterr().out

    def test_cli_drain_via_python_m_entry_point(self, tmp_path):
        """真实入口 `python -m orchestration.report_channel --drain` 可交付并打印（__main__ guard）。"""
        queue_file = tmp_path / "pending_notifications.json"
        c = chan(tmp_path)
        c.enqueue(level="high", title="ROLLBACK", detail="EPE 9.8 -> 11.0", experiment_id="EXP-R2")
        c.enqueue(level="low", title="KEEP_AS_BEST", detail="EPE 9.8", experiment_id="EXP-R1")
        root = Path(__file__).resolve().parents[1]
        env = {**os.environ, "PYTHONUTF8": "1"}  # 子进程固定 UTF-8 输出（Windows ANSI 码页坑）
        r = subprocess.run(
            [sys.executable, "-m", "orchestration.report_channel", "--drain",
             "--queue", str(queue_file)],
            capture_output=True, text=True, encoding="utf-8", cwd=str(root),
            env=env, timeout=60,
        )
        assert r.returncode == 0, r.stderr
        assert "[HIGH] ROLLBACK (EXP-R2)" in r.stdout
        assert "[LOW] KEEP_AS_BEST (EXP-R1)" in r.stdout
        # 打印即交付
        data = json.loads(queue_file.read_text(encoding="utf-8"))
        assert all(item["status"] == "delivered" for item in data["items"])
