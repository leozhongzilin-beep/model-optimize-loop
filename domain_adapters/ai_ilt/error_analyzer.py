"""M10: error_analyzer — 误差分析 (PRD §5.3 / Spec §23.1)。

- worst-case samples：按指标排序 Top-K
- pattern 分类：corner / dense / isolated / line-end（轻量几何启发式，numpy 实现，无固定尺寸依赖）
- pattern 分组指标：按类别聚合 mean
"""

from __future__ import annotations

import numpy as np


def worst_case(per_testcase: list[dict], metric: str = "EPE", k: int = 5) -> list[dict]:
    """按 metric 从劣到优返回 Top-K testcase。"""
    valid = [t for t in per_testcase if t.get(metric) is not None]
    valid.sort(key=lambda t: t[metric], reverse=True)
    return valid[:k]


def density(mask: np.ndarray, threshold: float = 0.5) -> float:
    fg = (np.asarray(mask) > threshold).astype(np.uint8)
    return float(fg.mean())


def density_class(d: float) -> str:
    """dense (>0.35) / medium / isolated (<0.05)。"""
    if d > 0.35:
        return "dense"
    if d < 0.05:
        return "isolated"
    return "medium"


def corner_count(mask: np.ndarray, threshold: float = 0.5) -> int:
    """2x2 L-shape 角点计数（像素级局部凸角启发式）。"""
    fg = (np.asarray(mask) > threshold).astype(np.uint8)
    h, w = fg.shape
    if h < 2 or w < 2:
        return 0
    patches = np.zeros((h - 1, w - 1, 4), dtype=np.int64)
    patches[..., 0] = fg[:-1, :-1]
    patches[..., 1] = fg[:-1, 1:]
    patches[..., 2] = fg[1:, :-1]
    patches[..., 3] = fg[1:, 1:]
    s = patches.sum(axis=-1)
    # 恰好 3 个前景像素（L 形）即角点候选
    return int((s == 3).sum())


def line_end_count(mask: np.ndarray, threshold: float = 0.5, min_run: int = 3) -> int:
    """水平/垂直线条末端计数（fg run 长度 >= min_run 且终止的像素数）。"""
    fg = (np.asarray(mask) > threshold).astype(np.uint8)
    h, w = fg.shape
    count = 0
    for row in fg:
        count += _run_end_count(row, min_run)
    for col in fg.T:
        count += _run_end_count(col, min_run)
    return count


def _run_end_count(seq: np.ndarray, min_run: int) -> int:
    """一维数组中的连续 fg 段，长度 >= min_run 的两端计数。"""
    count = 0
    run = 0
    for v in seq:
        if v:
            run += 1
        else:
            if run >= min_run:
                count += 2
            run = 0
    if run >= min_run:
        count += 2
    return count


def classify_mask(mask: np.ndarray, threshold: float = 0.5) -> dict:
    """单 mask 的 pattern 特征。"""
    d = density(mask, threshold)
    return {
        "density": d,
        "density_class": density_class(d),
        "corner_count": corner_count(mask, threshold),
        "line_end_count": line_end_count(mask, threshold),
        "fg_fraction": d,
    }


def group_metrics(
    per_testcase: list[dict],
    labels: list[str],
    metric: str = "EPE",
) -> dict[str, float]:
    """按 pattern 类别分组聚合 mean。labels[i] 对应 per_testcase[i] 的类别。"""
    groups: dict[str, list[float]] = {}
    for t, label in zip(per_testcase, labels):
        v = t.get(metric)
        if v is None:
            continue
        groups.setdefault(label, []).append(float(v))
    return {k: float(np.mean(v)) for k, v in groups.items()}
