"""M10 metric_parser 测试 (PRD §6 M10)。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domain_adapters.ai_ilt.metric_parser import parse_eval_output, parse_stdout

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
