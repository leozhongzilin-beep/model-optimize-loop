"""M1 证据信封测试 (PRD §1 + Q17)：组装 / 降采样 / 落盘 / registry 登记。"""

from __future__ import annotations

import json

from orchestration.evidence import (
    assemble_envelope,
    downsample_curve,
    persist_envelope,
    register_envelope,
)
from orchestration.registry import Registry


def _parsed_with_curves() -> dict:
    """parse_stdout 风格输出：eval 标量 + 两条曲线 + per_testcase + finetuned。"""
    return {
        "L2": 10500.0, "PVB": 150.0, "EPE": 345.0, "runtime_s": 0.43,
        "shots": 785.0, "per_testcase": [
            {"idx": 1, "L2": 12000.0, "PVB": 170.0, "EPE": 420.0, "shots": 790.0},
            {"idx": 2, "L2": 9000.0, "PVB": 130.0, "EPE": 270.0, "shots": 780.0},
        ],
        "finetuned": {"L2": 9500.0, "PVB": 130.0, "EPE": 300.0, "shots": 760.0},
        "eval_metric_curve": [
            {"epoch": 1, "L2": 11172.0, "PVB": 161.0, "EPE": 378.0},
            {"epoch": 2, "L2": 10800.0, "PVB": 155.0, "EPE": 360.0},
            {"epoch": 3, "L2": 10500.0, "PVB": 150.0, "EPE": 345.0},
        ],
        "train_loss_curve": [0.523, 0.411, 0.390],
    }


class TestAssembleEnvelope:
    def test_full_envelope_from_parsed(self):
        env = assemble_envelope(
            _parsed_with_curves(),
            experiment_id="EXP-0050", seed=2026, epochs=3,
            final={"L2": 10500.0, "PVB": 150.0, "EPE": 345.0},
            best={"L2": 11000.0, "PVB": 155.0, "EPE": 360.0},
        )
        assert env["experiment_id"] == "EXP-0050"
        assert env["seed"] == 2026
        assert env["epochs"] == 3
        assert env["train_loss_curve"] == [0.523, 0.411, 0.390]
        assert env["eval_metric_curve"][0] == {"epoch": 1, "L2": 11172.0, "PVB": 161.0, "EPE": 378.0}
        assert env["final"] == {"L2": 10500.0, "PVB": 150.0, "EPE": 345.0}
        assert env["best"] == {"L2": 11000.0, "PVB": 155.0, "EPE": 360.0}
        assert len(env["per_testcase"]) == 2
        assert env["per_testcase"][0]["idx"] == 1
        # finetuned_vs_initialized: finetuned - initialized 的有符号差
        # （finetuned 微调后 EPE 从 345 降到 300 → 负差表示改善）
        fvi = env["finetuned_vs_initialized"]
        assert set(fvi) == {"L2_delta", "EPE_delta"}
        assert fvi["EPE_delta"] == round(300.0 - 345.0, 6)

    def test_missing_curve_fields_are_signals(self):
        """缺字段=信号：无曲线输入 → 对应 key 缺失，不填占位 None。"""
        env = assemble_envelope(
            {"L2": 10500.0, "PVB": 150.0, "EPE": 345.0},
            experiment_id="EXP-0051", seed=2026, epochs=3,
            final={"L2": 10500.0, "PVB": 150.0, "EPE": 345.0}, best=None,
        )
        assert "train_loss_curve" not in env
        assert "eval_metric_curve" not in env
        assert "finetuned_vs_initialized" not in env
        assert env["best"] is None

    def test_best_omitted_when_none(self):
        env = assemble_envelope(
            {"EPE": 345.0}, experiment_id="EXP-0052", seed=2026, epochs=3,
            final={"EPE": 345.0}, best=None,
        )
        assert env["best"] is None

    def test_requires_experiment_id_and_final(self):
        import pytest

        with pytest.raises(TypeError):
            assemble_envelope({"EPE": 345.0}, experiment_id="EXP-0053", seed=2026, epochs=3)


class TestDownsample:
    def test_short_curve_unchanged(self):
        curve = [0.5, 0.4, 0.3]
        assert downsample_curve(curve, max_points=500) == curve

    def test_long_curve_downsampled_to_max_points(self):
        curve = [float(i) for i in range(1000)]
        out = downsample_curve(curve, max_points=10)
        assert len(out) <= 10
        assert out[0] == curve[0]    # 首点保留
        assert out[-1] == curve[-1]  # 末点保留
        # 均匀覆盖：中间点单调递增
        assert out == sorted(out)

    def test_downsample_preserves_ordered_fraction(self):
        curve = [float(i) for i in range(50)]
        out = downsample_curve(curve, max_points=7)
        assert out[0] == 0.0 and out[-1] == 49.0


class TestPersist:
    def test_persist_writes_json_file(self, tmp_path):
        env = assemble_envelope(
            _parsed_with_curves(), experiment_id="EXP-0054", seed=2026, epochs=3,
            final={"L2": 10500.0, "PVB": 150.0, "EPE": 345.0}, best=None,
        )
        p = persist_envelope(env, tmp_path)
        assert p.name == "EXP-0054.json"
        assert p.exists()
        loaded = json.loads(p.read_text(encoding="utf-8"))
        assert loaded["experiment_id"] == "EXP-0054"
        assert loaded["train_loss_curve"] == [0.523, 0.411, 0.390]

    def test_persist_creates_dir_and_returns_path(self, tmp_path):
        env = assemble_envelope(
            {"EPE": 345.0}, experiment_id="EXP-0055", seed=2026, epochs=3,
            final={"EPE": 345.0}, best=None,
        )
        evidence_dir = tmp_path / "memory" / "evidence"
        p = persist_envelope(env, evidence_dir)
        assert evidence_dir.exists()
        assert p.is_file()


class TestRegister:
    def test_register_envelope_in_registry(self, tmp_path):
        reg = Registry(tmp_path / "registry")
        uri = str(tmp_path / "memory" / "evidence" / "EXP-0056.json")
        register_envelope(reg, experiment_id="EXP-0056", uri=uri)
        rows = reg.conn.execute(
            "SELECT * FROM artifacts WHERE experiment_id='EXP-0056'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["type"] == "evidence_envelope"
        assert rows[0]["uri"] == uri

    def test_register_is_replacable_for_same_exp(self, tmp_path):
        reg = Registry(tmp_path / "registry")
        register_envelope(reg, experiment_id="EXP-0057", uri="/a.json")
        register_envelope(reg, experiment_id="EXP-0057", uri="/b.json")
        rows = reg.conn.execute(
            "SELECT * FROM artifacts WHERE experiment_id='EXP-0057'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["uri"] == "/b.json"
