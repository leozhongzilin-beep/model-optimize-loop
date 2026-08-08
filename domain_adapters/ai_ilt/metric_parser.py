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
# M1: 每 epoch 聚合评估行（instrumenter 按此格式注入训练循环末尾；与 [Initialized] 同构）
_EPOCH_EVAL_RE = re.compile(
    r"\[Epoch\s+(\d+)\]:\s*L2\s+(\d+)\s*;\s*PVBand\s+(\d+)\s*;\s*EPE\s+([\d.]+)"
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


def parse_curves(text: str) -> dict | None:
    """同时捕获 per-epoch 聚合评估行 + 完整 train-loss 曲线（M1，不再二选一）。

    - eval_metric_curve: [{"epoch", "L2", "PVB", "EPE"}, ...]（每 epoch 一行，按打印顺序）
    - train_loss_curve:  [float, ...]（完整 loss 序列）

    两者都为空返回 None（调用方据此判定 INSUFFICIENT_EVIDENCE）。
    """
    if not text:
        return None
    eval_metric_curve = []
    for m in _EPOCH_EVAL_RE.finditer(text):
        eval_metric_curve.append(
            {
                "epoch": int(m.group(1)),
                "L2": float(m.group(2)),
                "PVB": float(m.group(3)),
                "EPE": float(m.group(4)),
            }
        )
    train_loss_curve = [float(x) for x in _TRAIN_LOSS_RE.findall(text)]
    if not eval_metric_curve and not train_loss_curve:
        return None
    return {"eval_metric_curve": eval_metric_curve, "train_loss_curve": train_loss_curve}


def parse_stdout(text: str) -> dict | None:
    """runner 使用的总入口：评测指标 + 两条曲线同时捕获（不再二选一）。

    eval 标量（L2/PVB/EPE/runtime/shots/per_testcase/finetuned）为主；
    train-loss 统计（first/last/min）与两条曲线作为附加字段一并返回。
    全部缺失返回 None。
    """
    ev = parse_eval_output(text)
    curves = parse_curves(text) or {}
    if ev is None and not curves:
        return None
    out: dict = {**curves}
    if ev is not None:
        out.update(ev)
    losses = out.get("train_loss_curve") or []
    if losses:
        out["train_loss_last"] = losses[-1]
        out["train_loss_first"] = losses[0]
        out["train_loss_min"] = min(losses)
    return out
