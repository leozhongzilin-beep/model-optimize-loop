"""M10: metric_parser — 解析 lithobench 训练/评测输出为标准指标 (PRD §5.3)。

当前 `lithobench/model.py` 的 evaluate() 仅打印控制台（不返回结构化结果），因此本 parser 基于
实际输出行解析：

  [Testcase 1]: L2 12345; PVBand 123; EPE 456; Shots: 789
  [Initialized]: L2 12345; PVBand 123; EPE 456.0; Runtime: 0.42s; Shots: 789
  [Finetuned]: L2 12345; PVBand 123; EPE 456.0; Shots: 789

返回 None 表示解析失败（runner → INVALID / METRIC_PARSE_FAILURE）。
"""

from __future__ import annotations

import re

_INIT_RE = re.compile(
    r"\[Initialized\]:\s*L2\s+(\d+)\s*;\s*PVBand\s+(\d+)\s*;\s*EPE\s+([\d.]+)\s*;"
    r"\s*Runtime:\s*([\d.]+)s\s*;\s*Shots:\s*([\d.-]+)"
)
_FINETUNED_RE = re.compile(
    r"\[Finetuned\]:\s*L2\s+(\d+)\s*;\s*PVBand\s+(\d+)\s*;\s*EPE\s+([\d.]+)\s*;"
    r"\s*Shots:\s*([\d.-]+)"
)
_TESTCASE_RE = re.compile(
    r"\[Testcase\s+(\d+)\]:\s*L2\s+(\d+)\s*;\s*PVBand\s+(\d+)\s*;\s*EPE\s+([\d.]+)\s*;"
    r"\s*Shots:\s*([\d.-]+)"
)
_TRAIN_LOSS_RE = re.compile(r"(?:epoch|iter).{0,20}loss\s*[:=]?\s*([\d.eE+-]+)", re.IGNORECASE)


def parse_eval_output(text: str) -> dict | None:
    """解析评测输出 → 标准化指标 dict；无 [Initialized] 行返回 None。"""
    if not text:
        return None
    init = _INIT_RE.search(text)
    if init is None:
        return None
    metrics = {
        "L2": float(init.group(1)),
        "PVB": float(init.group(2)),
        "EPE": float(init.group(3)),
        "runtime_s": float(init.group(4)),
        "shots": float(init.group(5)),
        "per_testcase": [],
        "finetuned": None,
    }
    for m in _TESTCASE_RE.finditer(text):
        metrics["per_testcase"].append(
            {
                "idx": int(m.group(1)),
                "L2": float(m.group(2)),
                "PVB": float(m.group(3)),
                "EPE": float(m.group(4)),
                "shots": float(m.group(5)),
            }
        )
    fin = _FINETUNED_RE.search(text)
    if fin is not None:
        metrics["finetuned"] = {
            "L2": float(fin.group(1)),
            "PVB": float(fin.group(2)),
            "EPE": float(fin.group(3)),
            "shots": float(fin.group(4)),
        }
    return metrics


def parse_stdout(text: str) -> dict | None:
    """runner 使用的总入口：评测指标为主；无评测行时尝试训练 loss。"""
    ev = parse_eval_output(text)
    if ev is not None:
        return ev
    losses = [float(x) for x in _TRAIN_LOSS_RE.findall(text)]
    if losses:
        return {"train_loss_last": losses[-1], "train_loss_first": losses[0], "train_loss_min": min(losses)}
    return None
