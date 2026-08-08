"""M10 metric_parser 测试 (PRD §6 M10)。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domain_adapters.ai_ilt.metric_parser import parse_curves, parse_eval_output, parse_stdout

EVAL_TEXT = """\
[Testcase 1]: L2 12345; PVBand 123; EPE 456; Shots: 789
[Testcase 2]: L2 10000; PVBand 200; EPE 300; Shots: 800
[Initialized]: L2 11172; PVBand 161; EPE 378.0; Runtime: 0.42s; Shots: 794
[Evaluation]: Finetuning the masks with pixel-based ILT method
[Finetuned]: L2 9000; PVBand 120; EPE 250.0; Shots: 700
"""


def test_parse_initialized_metrics():
    m = parse_eval_output(EVAL_TEXT)
    assert m is not None
    assert m["L2"] == 11172.0
    assert m["PVB"] == 161.0
    assert m["EPE"] == 378.0
    assert m["runtime_s"] == 0.42
    assert m["shots"] == 794.0


def test_parse_per_testcase():
    m = parse_eval_output(EVAL_TEXT)
    assert len(m["per_testcase"]) == 2
    assert m["per_testcase"][0] == {"idx": 1, "L2": 12345.0, "PVB": 123.0, "EPE": 456.0, "shots": 789.0}
    assert m["per_testcase"][1]["idx"] == 2


def test_parse_finetuned():
    m = parse_eval_output(EVAL_TEXT)
    assert m["finetuned"]["EPE"] == 250.0
    assert m["finetuned"]["PVB"] == 120.0


def test_none_when_no_initialized_line():
    assert parse_eval_output("some random text without metrics") is None
    assert parse_eval_output("") is None


def test_parse_stdout_falls_back_to_train_loss():
    text = "epoch 1/10 loss 0.523\nepoch 2/10 loss 0.411\nepoch 3/10 loss 0.390\n"
    m = parse_stdout(text)
    assert m is not None
    assert m["train_loss_last"] == 0.390
    assert m["train_loss_min"] == 0.390


def test_parse_stdout_prefers_eval():
    m = parse_stdout("epoch loss 0.5\n" + EVAL_TEXT)
    assert "EPE" in m
    assert m["EPE"] == 378.0


# --------------------------------------------------------------------------- #
# M1: 同时捕获 per-epoch 聚合行 + train-loss 曲线（不再二选一）
# --------------------------------------------------------------------------- #

CURVE_TEXT = """\
Epoch 1/3 loss 0.523
[Epoch 1]: L2 11172; PVBand 161; EPE 378.0; Runtime: 0.42s; Shots: 794
Epoch 2/3 loss 0.411
[Epoch 2]: L2 10800; PVBand 155; EPE 360.0; Runtime: 0.42s; Shots: 790
Epoch 3/3 loss 0.390
[Epoch 3]: L2 10500; PVBand 150; EPE 345.0; Runtime: 0.43s; Shots: 785
[Initialized]: L2 10500; PVBand 150; EPE 345.0; Runtime: 0.43s; Shots: 785
[Finetuned]: L2 9500; PVBand 130; EPE 300.0; Shots: 760
"""


def test_parse_curves_extracts_both_curves_simultaneously():
    """M1: per-epoch 聚合行与 train-loss 曲线同时捕获，不再二选一。"""
    m = parse_curves(CURVE_TEXT)
    assert m is not None
    assert m["train_loss_curve"] == [0.523, 0.411, 0.390]
    assert m["eval_metric_curve"] == [
        {"epoch": 1, "L2": 11172.0, "PVB": 161.0, "EPE": 378.0},
        {"epoch": 2, "L2": 10800.0, "PVB": 155.0, "EPE": 360.0},
        {"epoch": 3, "L2": 10500.0, "PVB": 150.0, "EPE": 345.0},
    ]


def test_parse_curves_preserves_epoch_order():
    """曲线按 epoch 升序排列（与打印顺序一致）。"""
    m = parse_curves(CURVE_TEXT)
    epochs = [e["epoch"] for e in m["eval_metric_curve"]]
    assert epochs == [1, 2, 3]


def test_parse_curves_missing_epoch_lines_returns_epoch_list_only():
    """无 per-epoch 聚合行时 eval_metric_curve 为空列表；train-loss 曲线仍捕获。"""
    m = parse_curves("Epoch 1/3 loss 0.523\nEpoch 2/3 loss 0.411\n")
    assert m is not None
    assert m["eval_metric_curve"] == []
    assert m["train_loss_curve"] == [0.523, 0.411]


def test_parse_curves_missing_loss_lines_returns_loss_list_empty():
    """无 train-loss 行时 train_loss_curve 为空列表；聚合行仍捕获。"""
    m = parse_curves("[Epoch 1]: L2 11172; PVBand 161; EPE 378.0\n")
    assert m is not None
    assert m["train_loss_curve"] == []
    assert m["eval_metric_curve"][0]["EPE"] == 378.0


def test_parse_curves_none_when_no_curves():
    """既无聚合行也无 train-loss → None（调用方据此判定 INSUFFICIENT_EVIDENCE）。"""
    assert parse_curves("some random text without curves") is None
    assert parse_curves("") is None


def test_parse_stdout_now_carries_curves_alongside_eval():
    """parse_stdout 不再二选一：eval 标量 + 两条曲线同时返回（runner 读标量不受影响）。"""
    m = parse_stdout(CURVE_TEXT)
    assert m["EPE"] == 345.0  # 最终聚合 eval 标量（[Initialized] 行）
    assert m["train_loss_curve"] == [0.523, 0.411, 0.390]
    assert len(m["eval_metric_curve"]) == 3


def test_parse_stdout_train_only_includes_loss_curve():
    """无 eval 行时保持 train-loss 回退，且带上完整曲线。"""
    m = parse_stdout("epoch loss 0.523\nepoch loss 0.411\n")
    assert m["train_loss_last"] == 0.411
    assert m["train_loss_curve"] == [0.523, 0.411]
