"""M6 registry 测试 (PRD §6 M6)。"""

from orchestration.registry import Registry
from orchestration.schema import ExperimentRecord, ResearchGoal


def goal() -> ResearchGoal:
    return ResearchGoal(
        goal_id="GOAL-ILT-001",
        title="降低 EPE",
        domain="ai_ilt",
        primary_metric={"name": "EPE", "direction": "minimize", "target": 5.0},
        secondary_metrics=[
            {"name": "L2", "direction": "minimize", "max_standalone_regress": 0.10},
            {"name": "PVB", "direction": "minimize", "max_standalone_regress": 0.05},
        ],
    )


def record(exp_id, parent=None, status="COMPLETED") -> ExperimentRecord:
    return ExperimentRecord(
        experiment_id=exp_id,
        parent_id=parent,
        goal_id="GOAL-ILT-001",
        type="LOSS_CHANGE",
        status=status,
        commit=f"abc{exp_id[-2:]}",
        seed=2026,
        created_at=f"2026-08-01T00:00:0{exp_id[-1]}",
    )


def test_insert_and_query(tmp_path):
    reg = Registry(tmp_path)
    reg.insert_experiment(record("EXP-0001"))
    reg.insert_metrics("EXP-0001", {"EPE": 5.6, "L2": 10000.0, "PVB": 200.0})
    assert reg.get_experiment("EXP-0001")["experiment_id"] == "EXP-0001"
    assert reg.get_metrics("EXP-0001")["EPE"] == 5.6


def test_lineage(tmp_path):
    reg = Registry(tmp_path)
    reg.insert_experiment(record("EXP-0001"))
    reg.insert_experiment(record("EXP-0002", parent="EXP-0001"))
    reg.insert_experiment(record("EXP-0003", parent="EXP-0002"))
    assert reg.get_lineage("EXP-0003") == ["EXP-0003", "EXP-0002", "EXP-0001"]


def test_get_best_picks_minimized_primary(tmp_path):
    reg = Registry(tmp_path)
    reg.insert_experiment(record("EXP-0001"))
    reg.insert_metrics("EXP-0001", {"EPE": 5.6, "L2": 10000.0, "PVB": 200.0})
    reg.insert_experiment(record("EXP-0002"))
    reg.insert_metrics("EXP-0002", {"EPE": 5.1, "L2": 9900.0, "PVB": 190.0})
    best = reg.get_best(goal())
    assert best["experiment_id"] == "EXP-0002"


def test_best_requires_primary_metric_present(tmp_path):
    reg = Registry(tmp_path)
    reg.insert_experiment(record("EXP-0001"))
    reg.insert_metrics("EXP-0001", {"L2": 10000.0})  # 无主指标 → 不入 best
    assert reg.get_best(goal()) is None


def test_no_improvement_rounds(tmp_path):
    reg = Registry(tmp_path)
    reg.insert_experiment(record("EXP-0001"))
    reg.insert_decision("EXP-0001", "KEEP_AS_BEST", "ok")
    assert reg.no_improvement_rounds() == 0
    reg.insert_experiment(record("EXP-0002", parent="EXP-0001"))
    reg.insert_decision("EXP-0002", "REJECT", "no gain")
    reg.insert_experiment(record("EXP-0003", parent="EXP-0002"))
    reg.insert_decision("EXP-0003", "REJECT", "no gain")
    assert reg.no_improvement_rounds() == 2


def test_export_tsv(tmp_path):
    reg = Registry(tmp_path)
    reg.insert_experiment(record("EXP-0001"))
    reg.insert_metrics("EXP-0001", {"EPE": 5.6, "L2": 10000.0, "PVB": 200.0})
    reg.insert_decision("EXP-0001", "KEEP_AS_BEST", "ok")
    reg.insert_resource_usage("EXP-0001", gpu_hours=1.0, peak_memory_gb=8.0, runtime_s=3600.0)
    path = reg.export_tsv()
    text = open(path, encoding="utf-8").read()
    assert "experiment_id" in text
    assert "EXP-0001" in text
    assert "5.6" in text


def test_events_append_only(tmp_path):
    reg = Registry(tmp_path)
    reg.append_event({"experiment_id": "EXP-0001", "role": "experiment", "tool": "training.run",
                      "arguments_hash": "abc", "result_status": "SUCCESS", "duration_ms": 10})
    reg.append_event({"experiment_id": "EXP-0001", "role": "experiment", "tool": "training.run",
                      "arguments_hash": "def", "result_status": "SUCCESS", "duration_ms": 20})
    lines = reg.events_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert "abc" in lines[0]
