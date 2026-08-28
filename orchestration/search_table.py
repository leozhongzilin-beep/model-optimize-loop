"""M5: search_table — 结构化实验特征表, HPO / diagnostics 数据源.

从 registry 重建统一 experiment feature table，供 TPE/BO 和归因分析使用。
每行 = 一个完成实验的关键特征向量。
"""
from __future__ import annotations

import json
from typing import Any


def build_feature_table(
    registry,
    goal_metric: str = "EPE",
    direction: str = "minimize",
) -> list[dict[str, Any]]:
    """从 registry 重建完整实验特征表。

    Returns list of dict, each containing:
    - experiment_id, parent, phase, type, status
    - architecture_signature, training_protocol
    - loss_formulation, hyperparameters
    - seed, single_seed
    - metrics (EPE, L2, PVB, runtime)
    - decision, outcome
    - per_testcase metrics
    """
    conn = registry.conn
    rows = conn.execute(
        "SELECT experiment_id, parent_id, type, status, config, seed, single_seed "
        "FROM experiments ORDER BY experiment_id"
    ).fetchall()

    table = []
    for r in rows:
        exp_id, parent, exp_type, status, cfg_str, seed, single_seed = r
        cfg = json.loads(cfg_str) if cfg_str else {}
        phase = cfg.pop("_migrated_phase", "unknown")

        # Metrics
        metrics = registry.get_metrics(exp_id) or {}
        metrics.pop("per_testcase", None)

        # Decision
        dec_rows = conn.execute(
            "SELECT decision, reason, hypothesis_outcome FROM decisions "
            "WHERE experiment_id = ? ORDER BY id DESC LIMIT 1",
            (exp_id,),
        ).fetchall()
        decision = dec_rows[0][0] if dec_rows else "unknown"
        # The latest reason is intentionally omitted from the compact search-table row.
        outcome = dec_rows[0][2] if dec_rows else ""

        row = {
            "experiment_id": exp_id,
            "parent": parent,
            "phase": phase,
            "type": exp_type,
            "status": status,
            "architecture": cfg.get("variant", ""),
            "seed": seed,
            "single_seed": bool(single_seed),
            "metrics": {k: v for k, v in metrics.items()
                       if isinstance(v, (int, float))},
            "decision": decision,
            "hypothesis_outcome": outcome,
            "config_snapshot": cfg,
        }

        # Flatten key hyperparameters for search
        for k, v in cfg.items():
            if isinstance(v, (int, float, str, bool)) and not isinstance(v, bool):
                row[f"param_{k}"] = v

        table.append(row)

    return table


def filter_by_phase(table: list[dict], phase: str) -> list[dict]:
    """Filter table to a specific phase."""
    return [r for r in table if r.get("phase") == phase]


def to_dataframe(table: list[dict]):
    """Convert feature table to a pandas DataFrame (if available)."""
    try:
        import pandas as pd
        return pd.DataFrame(table)
    except ImportError:
        return table


def feature_matrix(table: list[dict], param_keys: list[str],
                   metric_key: str = "EPE") -> tuple:
    """Extract (x, y) feature matrix for HPO.

    x: parameter values (list of lists)
    y: metric values
    Returns (x, y, valid_rows) where valid_rows filters out missing values.
    """
    x, y, valid = [], [], []
    for row in table:
        metrics = row.get("metrics", {})
        if metric_key not in metrics:
            continue
        params = []
        missing = False
        for key in param_keys:
            val = row.get(f"param_{key}", row.get(key))
            if val is None or (isinstance(val, float) and val != val):  # NaN check
                missing = True
                break
            params.append(float(val) if isinstance(val, (int, float)) else 0.0)
        if missing:
            continue
        x.append(params)
        y.append(float(metrics[metric_key]))
        valid.append(row)
    return x, y, valid
