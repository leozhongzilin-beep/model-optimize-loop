"""M2: diagnosis_engine — 归因引擎（纯函数，Q18 判定表落地）。

输入证据信封 + baseline + 阈值 → 确定性分类失败模式（单标签 dominant）：
  INSUFFICIENT_EVIDENCE / OVERFITTING / PATTERN_REGRESSION / SEED_NOISE / UNKNOWN

设计约束（Q9/Q18/Q19）：
  - 纯函数：给定信封 → 确定性分类，无副作用，可完整黑盒 TDD
  - 信封缺关键字段不抛异常 → 返回 INSUFFICIENT_EVIDENCE
  - LR 过大（train 回升）/ 收敛平台（train 走平）显式不判过拟合 → UNKNOWN
  - 每条 Finding 带 evidence（信号命中/未命中）+ confidence，结论可审计
  - LLM 不参与本层：只输出分类 + next_hypotheses 留白（实验 agent 填对策）
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orchestration._common import load_yaml
from orchestration.schema import Diagnosis, Finding, utcnow_iso

# --------------------------------------------------------------------------- #
# 阈值参数（PRD §7 diagnosis 段默认值；从 ai_ilt.yaml 加载可覆盖）
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class DiagnosisParams:
    seed_noise_band: float = 0.02                 # Q18 门槛 & SEED_NOISE 判据
    max_attribution_rounds: int = 3               # 归因预算（Q10）
    train_decline_threshold: float = 0.01         # 后1/3 vs 前1/3 仍降
    train_divergence_threshold: float = 0.03      # train[-1] vs train_min 回升上限
    learned_before_best_threshold: float = 0.05   # best 前下降量下限
    pattern_top_fraction: float = 0.05            # PATTERN 集中度：退化最大的 top 比例
    pattern_top_decile_contribution: float = 0.60 # PATTERN_REGRESSION 判据（top 贡献占比阈值）
    overfit_eval_worsening_k: int = 5             # best 后 eval 恶化趋势窗口


_YAML_KEY_MAP = {
    "seed_noise_band": "seed_noise_band",
    "max_attribution_rounds": "max_attribution_rounds",
    "train_decline_threshold": "train_decline_threshold",
    "train_divergence_threshold": "train_divergence_threshold",
    "learned_before_best_threshold": "learned_before_best_threshold",
    "pattern_top_fraction": "pattern_top_fraction",
    "pattern_top_decile_contribution": "pattern_top_decile_contribution",
    "overfit_eval_worsening_k": "overfit_eval_worsening_k",
}


def load_diagnosis_params(yaml_path: str | Path | None = None) -> DiagnosisParams:
    """从 ai_ilt.yaml 的 diagnosis 段加载阈值；缺失键用 PRD §7 默认值。

    yaml_path 缺省 → policies/domain/ai_ilt.yaml（框架根）。
    """
    if yaml_path is None:
        yaml_path = Path(__file__).resolve().parents[1] / "policies" / "domain" / "ai_ilt.yaml"
    try:
        data = load_yaml(yaml_path).get("diagnosis", {})
    except FileNotFoundError:
        data = {}
    kwargs = {k: data[k] for k in _YAML_KEY_MAP if k in data}
    return DiagnosisParams(**kwargs)


# --------------------------------------------------------------------------- #
# 前置信号计算
# --------------------------------------------------------------------------- #


def _third_mean(curve: list[float], frac: float, from_front: bool) -> float | None:
    """前/后 frac 部分（至少 1 点）的均值。"""
    if not curve:
        return None
    n = len(curve)
    k = max(1, round(n * frac))
    seg = curve[:k] if from_front else curve[-k:]
    return sum(seg) / len(seg)


def _find_best_epoch(eval_curve: list[dict], best_epe: float, primary: str = "EPE") -> int | None:
    """在 eval_metric_curve 中找主指标最接近 best 的 epoch（1-based）。"""
    if not eval_curve:
        return None
    best_epoch = None
    best_gap = float("inf")
    for e in eval_curve:
        if e.get(primary) is None:
            continue
        gap = abs(float(e[primary]) - best_epe)
        if gap < best_gap:
            best_gap = gap
            best_epoch = int(e["epoch"])
    return best_epoch


def _eval_worsening_trend(
    eval_curve: list[dict], best_epoch: int | None, k: int, primary: str = "EPE"
) -> bool:
    """best 之后最后 K 个 eval 点的主指标是否呈恶化趋势（线性斜率符号）。

    无足够点（<2）或 best_epoch 未知 → False。
    """
    if best_epoch is None or not eval_curve:
        return False
    after = [float(e[primary]) for e in eval_curve if int(e["epoch"]) > best_epoch]
    if len(after) < 2:
        return False
    tail = after[-k:] if len(after) > k else after
    xs = list(range(len(tail)))
    mean_x = sum(xs) / len(xs)
    mean_y = sum(tail) / len(tail)
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, tail))
    den = sum((x - mean_x) ** 2 for x in xs)
    if den == 0:
        return False
    return num / den > 0  # EPE 上升 = 恶化


# --------------------------------------------------------------------------- #
# 主入口：diagnose
# --------------------------------------------------------------------------- #


def diagnose(
    *,
    envelope: dict[str, Any],
    baseline: dict[str, float],
    params: DiagnosisParams,
    best_metrics: dict[str, float] | None = None,
    primary_metric: str = "EPE",
) -> Diagnosis:
    """Q18 判定表落地。纯函数：信封 + baseline + 阈值 → Diagnosis。

    best_metrics 缺省取信封['best']（best checkpoint 指标）。信封缺关键字段
    （train_loss_curve / final / best / baseline_primary）→ INSUFFICIENT_EVIDENCE，不抛异常。
    primary_metric 参数化（缺省 EPE=ILT 定案），曲线形态判断跨域可复用。
    """
    exp_id = envelope.get("experiment_id", "unknown")
    primary = primary_metric

    # ---- 1) INSUFFICIENT_EVIDENCE（优先级最高；缺字段=信号 Q2） ----
    train_curve = envelope.get("train_loss_curve")
    final = envelope.get("final")
    best = best_metrics if best_metrics is not None else envelope.get("best")
    missing = []
    if not isinstance(train_curve, list) or len(train_curve) == 0:
        missing.append("train_loss_curve")
    if not isinstance(final, dict) or final.get(primary) is None:
        missing.append("final")
    if not isinstance(best, dict) or best.get(primary) is None:
        missing.append("best")
    # baseline 缺主指标同样视为证据不足（不得用 final 捏造基准，否则 per-testcase 退化
    # 相对自身被居中归零 → 虚判 PATTERN_REGRESSION）
    if baseline.get(primary) is None:
        missing.append("baseline_primary")
    if missing:
        return Diagnosis(
            experiment_id=exp_id,
            summary=f"证据不足：缺 {', '.join(missing)}",
            failure_mode="INSUFFICIENT_EVIDENCE",
            findings=[
                Finding(
                    type="RISK",
                    claim=f"信封缺关键字段 {', '.join(missing)}，无法归因",
                    evidence=[f"missing_fields={','.join(missing)}"],
                    confidence=1.0,
                )
            ],
            created_at=utcnow_iso(),
        )

    # ---- 2) 前置信号 ----
    curve: list[float] = [float(x) for x in train_curve]
    final_epe = float(final[primary])
    best_epe = float(best[primary])
    base_epe = float(baseline[primary])

    eval_curve = envelope.get("eval_metric_curve") or []
    best_epoch = _find_best_epoch(eval_curve, best_epe, primary)

    # learned_before_best: best 前 train loss 相对下降 ≥ threshold
    # best_epoch 是 eval 全量空间（1..epochs）；train 曲线可能被降采样（Q17 ≤500 点），
    # 需把 best_epoch 映射到降采样空间再索引，否则 >500 epoch 时过拟合永不可达。
    learned_before_best = False
    if best_epoch is not None and best_epoch > 1:
        n_full = int(envelope.get("epochs") or len(eval_curve) or len(curve))
        n_sampled = len(curve)
        if n_full > 1 and n_sampled > 1:
            # 0-based 映射：best_epoch(1-based) → sampled_idx
            best_idx = round((best_epoch - 1) * (n_sampled - 1) / (n_full - 1))
        else:
            best_idx = best_epoch - 1
        before = curve[:best_idx]
        if before:
            start, end = before[0], before[-1]
            if start > 0 and (start - end) / start >= params.learned_before_best_threshold:
                learned_before_best = True

    # train_still_declining: 后 1/3 均值 < 前 1/3 均值 × (1 − threshold)
    front = _third_mean(curve, 1 / 3, from_front=True)
    back = _third_mean(curve, 1 / 3, from_front=False)
    train_still_declining = (
        front is not None
        and back is not None
        and back < front * (1 - params.train_decline_threshold)
    )

    # train_not_diverging: train[-1] ≤ train_min × (1 + threshold)
    train_min = min(curve)
    train_not_diverging = curve[-1] <= train_min * (1 + params.train_divergence_threshold)

    # final_worse_than_best: final > best × (1 + band)
    final_worse_than_best = final_epe > best_epe * (1 + params.seed_noise_band)

    # eval_worsening_trend: best 后最后 K 个 eval 恶化（置信度增强，非硬证据）
    eval_worsening = _eval_worsening_trend(
        eval_curve, best_epoch, params.overfit_eval_worsening_k, primary
    )

    signals = {
        "learned_before_best": learned_before_best,
        "train_still_declining": train_still_declining,
        "train_not_diverging": train_not_diverging,
        "final_worse_than_best": final_worse_than_best,
        "eval_worsening_trend": eval_worsening,
    }
    signal_evidence = [f"{k}={v}" for k, v in signals.items()]

    # ---- 3) OVERFITTING：四证据 AND（final_worse ∧ train↓ ∧ 未回升 ∧ best 前有学习） ----
    if (
        final_worse_than_best
        and train_still_declining
        and train_not_diverging
        and learned_before_best
    ):
        conf = 0.9 if eval_worsening else 0.8
        return Diagnosis(
            experiment_id=exp_id,
            summary=(
                f"过拟合：final_EPE {best_epe}->{final_epe} 恶化且 train 仍在降、未回升、"
                f"best 前有实质学习"
            ),
            failure_mode="OVERFITTING",
            findings=[
                Finding(
                    type="NEGATIVE",
                    claim="四证据 AND 命中 → 过拟合",
                    evidence=signal_evidence,
                    confidence=conf,
                )
            ],
            created_at=utcnow_iso(),
        )

    # ---- 4) PATTERN_REGRESSION：主指标退化（final_worse）∧ top 5% 退化贡献 ≥ 60% ----
    # 无退化门槛：实验整体改善时即使 testcase 相对均值集中也不得判 PATTERN（review MEDIUM2）
    per_testcase = envelope.get("per_testcase")
    if final_worse_than_best and isinstance(per_testcase, list) and len(per_testcase) > 0:
        regress = [max(0.0, float(t[primary]) - base_epe) for t in per_testcase if t.get(primary) is not None]
        total = sum(regress)
        if total > 0:
            regress.sort(reverse=True)
            n_top = max(1, round(params.pattern_top_fraction * len(regress)))
            top_contrib = sum(regress[:n_top])
            ratio = top_contrib / total
            if ratio >= params.pattern_top_decile_contribution:
                return Diagnosis(
                    experiment_id=exp_id,
                    summary=(
                        f"模式退化：top {n_top}/{len(regress)} testcase 贡献 "
                        f"{ratio:.0%} 退化量（≥ {params.pattern_top_decile_contribution:.0%}）"
                    ),
                    failure_mode="PATTERN_REGRESSION",
                    findings=[
                        Finding(
                            type="NEGATIVE",
                            claim="退化集中于少数 testcase（几何/布局模式）",
                            evidence=[
                                f"top{n_top}_contribution={ratio:.3f}",
                                f"threshold={params.pattern_top_decile_contribution}",
                                *signal_evidence,
                            ],
                            confidence=0.75,
                        )
                    ],
                    created_at=utcnow_iso(),
                )

    # ---- 5) SEED_NOISE：主指标退化 0 < |Δ| < band 且无上述信号 ----
    if base_epe > 0:
        rel_regress = (final_epe - base_epe) / base_epe
        if 0 < rel_regress < params.seed_noise_band:
            return Diagnosis(
                experiment_id=exp_id,
                summary=(
                    f"种子噪声：主指标退化 {rel_regress:.1%}（< band "
                    f"{params.seed_noise_band:.0%}），无明显失败模式"
                ),
                failure_mode="SEED_NOISE",
                findings=[
                    Finding(
                        type="NEUTRAL",
                        claim="退化在噪声带内，需追加 seed 确认实验",
                        evidence=[
                            f"primary_regress_rel={rel_regress:.4f}",
                            f"seed_noise_band={params.seed_noise_band}",
                            *signal_evidence,
                        ],
                        confidence=0.7,
                    )
                ],
                created_at=utcnow_iso(),
            )

    # ---- 6) UNKNOWN：有退化但无以上信号 → 转 LLM 判断 ----
    return Diagnosis(
        experiment_id=exp_id,
        summary="无法由确定性信号归因（LR 过大 / 欠拟合 / 其他）→ 转 LLM 判断",
        failure_mode="UNKNOWN",
        findings=[
            Finding(
                type="NEUTRAL",
                claim="有退化但无确定性失败模式信号",
                evidence=signal_evidence,
                confidence=0.4,
            )
        ],
        created_at=utcnow_iso(),
    )


__all__ = ["DiagnosisParams", "load_diagnosis_params", "diagnose"]
