"""Test Structured Search Table + HPO Adapter."""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestration.registry import Registry
from orchestration.search_table import build_feature_table, filter_by_phase, feature_matrix
from orchestration.hpo_adapter import HPOSearchSpace, RandomSearch, HPOAdapter
from orchestration.schema import ExperimentRecord, utcnow_iso


class TestSearchTable:
    def test_build_from_registry(self, tmp_path):
        r = Registry(tmp_path / "reg")
        rec = ExperimentRecord(
            experiment_id="EXP-T1", goal_id="G1", type="HYPERPARAMETER_SEARCH",
            status="COMPLETED", config={"lr": 2e-4, "_migrated_phase": "P4"},
            metrics={"EPE": 5.6}, seed=2026, single_seed=True,
            created_at=utcnow_iso(), completed_at=utcnow_iso(),
        )
        r.insert_experiment(rec)
        r.insert_metrics("EXP-T1", {"EPE": 5.6, "L2": 36000}, "test", "mean")

        table = build_feature_table(r)
        assert len(table) >= 1
        assert table[0]["experiment_id"] == "EXP-T1"
        assert table[0]["phase"] == "P4"
        assert table[0]["metrics"]["EPE"] == 5.6

    def test_filter_by_phase(self):
        table = [
            {"experiment_id": "A", "phase": "P0", "metrics": {"EPE": 12}},
            {"experiment_id": "B", "phase": "P4", "metrics": {"EPE": 5}},
        ]
        p0 = filter_by_phase(table, "P0")
        assert len(p0) == 1
        assert p0[0]["experiment_id"] == "A"

    def test_feature_matrix(self):
        table = [
            {"experiment_id": "A", "param_lr": 1e-4, "param_wd": 0.0, "metrics": {"EPE": 6.0}},
            {"experiment_id": "B", "param_lr": 2e-4, "param_wd": 0.01, "metrics": {"EPE": 5.0}},
        ]
        X, y, valid = feature_matrix(table, ["lr", "wd"])
        assert len(X) == 2
        assert len(y) == 2
        assert y[0] == 6.0


class TestHPOSearchSpace:
    def test_from_tunable_params(self):
        tunable = [
            {"name": "lr", "type": "float", "min": 1e-5, "max": 1e-3},
            {"name": "epochs", "type": "int", "min": 1, "max": 20},
            {"name": "pretrain", "type": "bool"},
        ]
        space = HPOSearchSpace.from_tunable_params(tunable)
        assert "lr" in space.params
        assert space.params["lr"]["type"] == "float"
        assert space.params["epochs"]["type"] == "int"

    def test_random_search(self):
        space = HPOSearchSpace({
            "lr": {"type": "float", "min": 1e-4, "max": 1e-3},
        })
        rs = RandomSearch(space, seed=42)
        proposals = [rs.suggest() for _ in range(10)]
        for p in proposals:
            assert 1e-4 <= p["lr"] <= 1e-3

    def test_hpo_adapter_default(self):
        space = HPOSearchSpace({
            "lr": {"type": "float", "min": 1e-4, "max": 3e-4},
        })
        adapter = HPOAdapter("random", space)
        p = adapter.suggest()
        assert "lr" in p
        assert 1e-4 <= p["lr"] <= 3e-4
