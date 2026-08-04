"""M10 error_analyzer 测试。"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domain_adapters.ai_ilt.error_analyzer import (
    classify_mask,
    corner_count,
    density,
    density_class,
    group_metrics,
    line_end_count,
    worst_case,
)


def test_worst_case_sorts_desc():
    tc = [{"idx": i, "EPE": float(100 - i)} for i in range(10)]
    top = worst_case(tc, metric="EPE", k=3)
    assert [t["idx"] for t in top] == [0, 1, 2]  # idx0 EPE=100 最差


def test_density_classification():
    assert density_class(0.5) == "dense"
    assert density_class(0.2) == "medium"
    assert density_class(0.01) == "isolated"


def test_corner_count_detects_l_shape():
    mask = np.zeros((10, 10))
    mask[:4, :4] = 1  # 4x4 实心块 → 内部是平面，无 L 角；但角点判定基于 2x2 三像素
    mask[6, 6] = 1
    mask[6, 7] = 1
    mask[7, 6] = 1  # L 形（缺少右下）
    assert corner_count(mask) >= 1


def test_line_end_count():
    mask = np.zeros((10, 10))
    mask[2, 2:6] = 1  # 水平线长 4 → 两端各 1 个 end
    assert line_end_count(mask, min_run=3) == 2


def test_classify_mask_fields():
    mask = np.zeros((20, 20))
    mask[3:17, 3:17] = 1  # 14x14/400 = 0.49 → dense
    feat = classify_mask(mask)
    assert feat["density_class"] == "dense"
    assert feat["density"] > 0.35
    assert feat["corner_count"] >= 0
    assert feat["line_end_count"] >= 0


def test_group_metrics():
    tc = [
        {"idx": 1, "EPE": 10.0},
        {"idx": 2, "EPE": 20.0},
        {"idx": 3, "EPE": 30.0},
    ]
    labels = ["dense", "dense", "isolated"]
    g = group_metrics(tc, labels, metric="EPE")
    assert g["dense"] == 15.0
    assert g["isolated"] == 30.0
