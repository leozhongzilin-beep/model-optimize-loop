"""M3 修改报告测试：ChangeReport 追加式记录 + 决策回填 + 人类可读渲染 (PRD scope 7/8)。

每轮代码/配置改动自动生成一条报告（原因/预期/改动点），决策后回填结果。
数据存 CHANGE_REPORT.jsonl（追加式），人类视图 CHANGE_REPORT.md（渲染）。
"""

from pathlib import Path

from orchestration.change_report import ChangeReport
from orchestration.schema import Decision, ResearchGoal


def goal() -> ResearchGoal:
    return ResearchGoal(
        goal_id="GOAL-ILT-001", title="t", domain="ai_ilt",
        primary_metric={"name": "EPE", "direction": "minimize", "target": None, "min_improvement": 0.02},
    )


def report(root: Path) -> ChangeReport:
    return ChangeReport(root, report_file=root / "CHANGE_REPORT.md")


class TestRecordCommit:
    def test_record_commit_appends_pending_entry(self, tmp_path):
        r = report(tmp_path)
        entry = r.record_commit(
            experiment_id="EXP-0043", change_type="LOSS_CHANGE",
            reason="corner EPE 高，损失对边界惩罚不足",
            expected_outcome={"EPE": "下降 ≥5%"},
            changed_files=["dev/losses/corner_loss.py"],
            changes={"loss.weight": 0.1}, hypothesis="corner loss 降低 corner EPE",
            parent_run_id="EXP-0038",
        )
        assert entry["experiment_id"] == "EXP-0043"
        assert entry["change_type"] == "LOSS_CHANGE"
        assert entry["reason"] == "corner EPE 高，损失对边界惩罚不足"
        assert entry["expected_outcome"] == {"EPE": "下降 ≥5%"}
        assert entry["changed_files"] == ["dev/losses/corner_loss.py"]
        assert entry["changes"] == {"loss.weight": 0.1}
        assert entry["status"] == "PENDING_RESULT"
        assert entry["seq"] == 1
        assert entry["result"] is None
        assert (tmp_path / "CHANGE_REPORT.jsonl").exists()

    def test_record_commit_appends_accumulatively(self, tmp_path):
        r = report(tmp_path)
        r.record_commit(experiment_id="EXP-0043", change_type="LOSS_CHANGE",
                        reason="r1", expected_outcome={}, changed_files=["a.py"], changes={})
        r.record_commit(experiment_id="EXP-0044", change_type="HYPERPARAMETER_SEARCH",
                        reason="r2", expected_outcome={}, changed_files=["b.py"], changes={"lr": 0.1})
        entries = r.load()
        assert [e["experiment_id"] for e in entries] == ["EXP-0043", "EXP-0044"]
        assert [e["seq"] for e in entries] == [1, 1]


class TestBackfill:
    def test_backfill_result_updates_latest_pending(self, tmp_path):
        r = report(tmp_path)
        r.record_commit(experiment_id="EXP-0043", change_type="LOSS_CHANGE",
                        reason="corner loss", expected_outcome={"EPE": "下降"},
                        changed_files=["dev/a.py"], changes={"loss.weight": 0.1})
        updated = r.backfill_result(
            experiment_id="EXP-0043",
            decision=Decision(experiment_id="EXP-0043", decision="ROLLBACK",
                              reason="primary_regressed_rollback",
                              evidence=["EPE: 5.6 -> 6.0 (rel -0.071)"]),
            result={"EPE": 6.0}, baseline={"EPE": 5.6}, goal=goal(),
        )
        assert updated is not None
        assert updated["status"] == "RESULT_BACKFILLED"
        assert updated["result"]["decision"] == "ROLLBACK"
        assert updated["result"]["reason"] == "primary_regressed_rollback"
        assert updated["result"]["evidence"][0].startswith("EPE: 5.6")
        assert updated["result"]["delta_rel"] == round((5.6 - 6.0) / 5.6, 6)
        # 持久化后可读回
        assert r.load()[0]["status"] == "RESULT_BACKFILLED"

    def test_backfill_unknown_experiment_noop(self, tmp_path):
        r = report(tmp_path)
        r.record_commit(experiment_id="EXP-0043", change_type="LOSS_CHANGE",
                        reason="r", expected_outcome={}, changed_files=["a.py"], changes={})
        assert r.backfill_result(
            experiment_id="EXP-9999",
            decision=Decision(experiment_id="EXP-9999", decision="REJECT", reason="x"),
        ) is None
        assert r.load()[0]["status"] == "PENDING_RESULT"

    def test_backfill_idempotent_does_not_restamp_delivered(self, tmp_path):
        # 已回填条目不再重复盖章（崩溃重算决策路径安全；created_at 保持首次回填时间）
        r = report(tmp_path)
        r.record_commit(experiment_id="EXP-0043", change_type="LOSS_CHANGE",
                        reason="r", expected_outcome={}, changed_files=["a.py"], changes={})
        first = r.backfill_result(
            experiment_id="EXP-0043",
            decision=Decision(experiment_id="EXP-0043", decision="ROLLBACK", reason="y"),
            result={"EPE": 6.0}, baseline={"EPE": 5.6}, goal=goal(),
        )
        assert first is not None and first["status"] == "RESULT_BACKFILLED"
        # 第二次 backfill：最新条目已回填，无待回填条目 → no-op
        assert r.backfill_result(
            experiment_id="EXP-0043",
            decision=Decision(experiment_id="EXP-0043", decision="REJECT", reason="z"),
            result={"EPE": 6.0}, baseline={"EPE": 5.6}, goal=goal(),
        ) is None
        persisted = r.load()[0]
        assert persisted["status"] == "RESULT_BACKFILLED"
        assert persisted["result"]["created_at"] == first["result"]["created_at"]
        assert persisted["result"]["decision"] == "ROLLBACK"  # 未被第二次覆盖


class TestRender:
    def test_write_markdown_renders_human_readable(self, tmp_path):
        r = report(tmp_path)
        r.record_commit(experiment_id="EXP-0043", change_type="LOSS_CHANGE",
                        reason="corner EPE 高，损失对边界惩罚不足",
                        expected_outcome={"EPE": "下降 ≥5%"},
                        changed_files=["dev/losses/corner_loss.py"],
                        changes={"loss.weight": 0.1})
        r.backfill_result(
            experiment_id="EXP-0043",
            decision=Decision(experiment_id="EXP-0043", decision="ROLLBACK",
                              reason="primary_regressed_rollback"),
            result={"EPE": 6.0}, baseline={"EPE": 5.6}, goal=goal(),
        )
        md_path = r.write_markdown()
        text = md_path.read_text(encoding="utf-8")
        assert "EXP-0043" in text
        assert "corner EPE 高" in text            # 为何改
        assert "corner_loss.py" in text           # 改动点
        assert "下降 ≥5%" in text                  # 预期
        assert "ROLLBACK" in text                 # 结果回填
        assert "primary_regressed_rollback" in text


class TestLoad:
    def test_pending_filters_by_experiment(self, tmp_path):
        r = report(tmp_path)
        r.record_commit(experiment_id="EXP-0043", change_type="LOSS_CHANGE",
                        reason="r1", expected_outcome={}, changed_files=["a.py"], changes={})
        r.record_commit(experiment_id="EXP-0044", change_type="LOSS_CHANGE",
                        reason="r2", expected_outcome={}, changed_files=["b.py"], changes={})
        pending = r.pending(experiment_id="EXP-0044")
        assert [e["experiment_id"] for e in pending] == ["EXP-0044"]

    def test_default_report_file_is_framework_root(self, tmp_path):
        r = ChangeReport(tmp_path)
        assert r.report_file == tmp_path / "CHANGE_REPORT.md"
        assert r.data_file == tmp_path / "CHANGE_REPORT.jsonl"
