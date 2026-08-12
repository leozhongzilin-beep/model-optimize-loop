"""M1: evidence — 证据信封组装 + 落盘 + registry 登记 (归因闭环 PRD §1 / Q17)。

每个进入 loop 的训练方法在训练结束后组装证据信封，供归因引擎确定性分类：

  envelope = {
    "experiment_id": str, "seed": int, "epochs": int,
    "train_loss_curve": [float, ...],          # 全部；>500 点降采样
    "eval_metric_curve": [{"epoch","L2","PVB","EPE"}, ...],  # 每 epoch 一行
    "final": {"L2","PVB","EPE"},               # 最终权重指标
    "best": {"L2","PVB","EPE"},                # best checkpoint 指标（Q18 门槛）
    "per_testcase": [{"idx","L2","PVB","EPE"}, ...],  # 仅最终 epoch
    "finetuned_vs_initialized": {"L2_delta","EPE_delta"},
    # M7: Extended telemetry fields (all optional — missing → INSUFFICIENT_DIAGNOSTIC_EVIDENCE)
    "loss_component_curves": {stage: {term: [float]}},  # per-term loss trajectories
    "gradient_norms": {stage: {epoch: {global, nn1, nn2}}},  # sparse gradient sampling
    "update_ratios": {stage: {epoch: {nn1, nn2, full}}},  # update/weight ratio
    "mask_statistics": {stage: {epoch: {mean, binary_fraction, ...}}},  # mask evolution
    "per_testcase_detailed": [{idx, L2, PVB, EPE, pattern_type}],  # with pattern classification
    "best_epoch_info": {epoch, step, metric},  # when was best checkpoint
    "stage_transitions": [{from_stage, to_stage, metrics}],  # cross-stage error propagation
    "numerical_health": {nan_count, inf_count, grad_clip_count, oom, peak_memory},
  }

缺字段=信号：曲线/差值等可选字段缺失时 key 直接不出现（或 best 为 None），
归因引擎据此判定 INSUFFICIENT_EVIDENCE，而非伪造占位值。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from orchestration._common import write_text_atomic

DEFAULT_MAX_CURVE_POINTS = 500


def downsample_curve(curve: list[float], max_points: int = DEFAULT_MAX_CURVE_POINTS) -> list[float]:
    """均匀降采样到 max_points，保留首末点与整体形状（单调输入保持有序）。

    len <= max_points 时原样返回；否则按索引均匀取样。
    """
    n = len(curve)
    if n <= max_points:
        return list(curve)
    if max_points < 2:
        raise ValueError("max_points 必须 >= 2（需保留首末点）")
    step = (n - 1) / (max_points - 1)
    idx = sorted({round(i * step) for i in range(max_points)})
    return [curve[i] for i in idx]


def assemble_envelope(
    parsed: dict[str, Any],
    *,
    experiment_id: str,
    seed: int | None,
    epochs: int | None,
    final: dict[str, float],
    best: dict[str, float] | None,
) -> dict[str, Any]:
    """把 parse_stdout 输出（+上下文）组装成证据信封。缺字段=信号，不抛异常。

    - train_loss_curve / eval_metric_curve 取自 parsed（缺则 key 缺失）
    - finetuned_vs_initialized: 最终 epoch 聚合 - finetuned 行的绝对差
      （final 为 [Initialized] 行聚合；finetuned 行打印微调后权重——PRD Q2）
    """
    env: dict[str, Any] = {"experiment_id": experiment_id, "seed": seed, "epochs": epochs}

    if "train_loss_curve" in parsed and parsed["train_loss_curve"]:
        env["train_loss_curve"] = downsample_curve(
            [float(x) for x in parsed["train_loss_curve"]]
        )
    if "eval_metric_curve" in parsed and parsed["eval_metric_curve"]:
        env["eval_metric_curve"] = parsed["eval_metric_curve"]

    env["final"] = final
    env["best"] = best

    if parsed.get("per_testcase"):
        env["per_testcase"] = [
            {k: t.get(k) for k in ("idx", "L2", "PVB", "EPE")}
            for t in parsed["per_testcase"]
        ]

    fin = parsed.get("finetuned")
    if isinstance(fin, dict) and final:
        # finetuned_vs_initialized = finetuned − initialized 的有符号差
        # （EPE 微调后降低 → 负差表示改善；正差表示微调恶化）
        env["finetuned_vs_initialized"] = {
            "L2_delta": round(float(fin.get("L2", 0.0)) - float(final.get("L2", 0.0)), 6),
            "EPE_delta": round(float(fin.get("EPE", 0.0)) - float(final.get("EPE", 0.0)), 6),
        }
    return env


def persist_envelope(envelope: dict[str, Any], evidence_dir: str | Path) -> Path:
    """信封落盘 `evidence_dir/<experiment_id>.json`（原子写，崩溃不损坏既有文件）。"""
    path = Path(evidence_dir) / f"{envelope['experiment_id']}.json"
    write_text_atomic(path, json.dumps(envelope, ensure_ascii=False, indent=2))
    return path


def register_envelope(registry, *, experiment_id: str, uri: str) -> dict:
    """信封在 registry artifacts 表登记（类型 evidence_envelope，可替换）。"""
    import hashlib

    size = Path(uri).stat().st_size if Path(uri).exists() else 0
    sha = hashlib.sha256(Path(uri).read_bytes()).hexdigest() if Path(uri).exists() else ""
    artifact_id = f"{experiment_id}.envelope"
    registry.insert_artifact(
        experiment_id=experiment_id,
        artifact_id=artifact_id,
        artifact_type="evidence_envelope",
        uri=uri,
        sha256=sha,
        size=size,
        retention="keep",
    )
    return {"artifact_id": artifact_id, "experiment_id": experiment_id, "uri": uri}


__all__ = [
    "downsample_curve",
    "assemble_envelope",
    "persist_envelope",
    "register_envelope",
    "DEFAULT_MAX_CURVE_POINTS",
]
