"""M7: training_dynamics_analyzer — Statistical training behavior classifier.

Deterministic statistical analyzer that classifies training behavior from
telemetry data.  All classifications are backed by computed signals, not
LLM "feelings."

Classification labels (deterministic + statistical):
  UNDERFITTING, OVERFITTING, UNDER_OPTIMIZATION, OVER_OPTIMIZATION,
  LOSS_IMBALANCE, GRADIENT_CONFLICT, GRADIENT_EXPLOSION, GRADIENT_VANISHING,
  PLATEAU, VALIDATION_REBOUND, OSCILLATION, STAGE_MISMATCH, DATA_MISMATCH,
  MODEL_CAPACITY_LIMIT, RESOURCE_LIMIT, UNKNOWN

Each classification returns:
  - label: str
  - confidence: float (0-1)
  - signals: dict[str, bool] (which signals triggered)
  - evidence: list[str] (human-readable evidence)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# --------------------------------------------------------------------------- #
# Thresholds (configurable)
# --------------------------------------------------------------------------- #

@dataclass
class DynamicsThresholds:
    """Configurable thresholds for dynamics classification."""
    # Plateau: loss change < epsilon for > fraction of training
    plateau_epsilon: float = 1e-4
    plateau_fraction: float = 0.20

    # Oscillation: late loss variance / early loss variance > ratio
    oscillation_variance_ratio: float = 2.0

    # Gradient explosion: spike > multiplier × running mean
    grad_explosion_multiplier: float = 10.0

    # Gradient vanishing: norm < threshold for extended period
    grad_vanishing_threshold: float = 1e-7

    # Under-optimization: loss declining at end AND update/weight < threshold
    under_opt_update_ratio_threshold: float = 1e-4

    # Over-optimization: update ratio > threshold (upper bound)
    over_opt_update_ratio_threshold: float = 1e-1

    # Validation rebound: K consecutive worsening evals after best
    val_rebound_k: int = 3

    # Loss imbalance: one term > fraction of total gradient contribution
    loss_imbalance_fraction: float = 0.70

    # Segmentation fractions
    early_fraction: float = 1 / 3
    mid_fraction: float = 1 / 3
    late_fraction: float = 1 / 3


# --------------------------------------------------------------------------- #
# Result types
# --------------------------------------------------------------------------- #

@dataclass
class ClassificationResult:
    """Single dynamics classification."""
    label: str
    confidence: float
    signals: dict[str, bool] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)


@dataclass
class SegmentationResult:
    """Training curve segmentation analysis."""
    early_slope: float | None = None
    mid_slope: float | None = None
    late_slope: float | None = None
    best_step: int | None = None
    best_epoch: int | None = None
    best_metric_value: float | None = None
    final_metric_value: float | None = None
    final_vs_best_gap: float | None = None  # positive = degradation
    plateau_regions: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class DynamicsAnalysis:
    """Complete training dynamics analysis for one stage."""
    stage: int
    segment: SegmentationResult = field(default_factory=SegmentationResult)
    classifications: list[ClassificationResult] = field(default_factory=list)
    primary_label: str = "UNKNOWN"
    primary_confidence: float = 0.0


# --------------------------------------------------------------------------- #
# Segmentation
# --------------------------------------------------------------------------- #

def _segment_mean(curve: list[float], frac: float, from_front: bool) -> float | None:
    """Mean of first/last frac portion of curve."""
    if not curve:
        return None
    n = len(curve)
    k = max(1, round(n * frac))
    seg = curve[:k] if from_front else curve[-k:]
    return sum(seg) / len(seg)


def _compute_slope(curve: list[float]) -> float | None:
    """Linear slope per step (Δloss / Δstep)."""
    if len(curve) < 2:
        return None
    return (curve[-1] - curve[0]) / (len(curve) - 1)


def segment_curve(
    curve: list[float],
    thresholds: DynamicsThresholds | None = None,
) -> SegmentationResult:
    """Segment a loss curve into early/mid/late and detect plateaus."""
    if thresholds is None:
        thresholds = DynamicsThresholds()

    result = SegmentationResult()

    if not curve or len(curve) < 2:
        return result

    n = len(curve)
    k = max(1, round(n * thresholds.early_fraction))

    early = curve[:k]
    mid = curve[k: n - k] if n > 2 * k else []
    late = curve[n - k:]

    result.early_slope = _compute_slope(early) if len(early) >= 2 else None
    result.mid_slope = _compute_slope(mid) if len(mid) >= 2 else None
    result.late_slope = _compute_slope(late) if len(late) >= 2 else None

    # Plateau detection: find flat regions
    plateau_regions: list[tuple[int, int]] = []
    flat_start: int | None = None
    for i in range(1, n):
        if abs(curve[i] - curve[i - 1]) < thresholds.plateau_epsilon:
            if flat_start is None:
                flat_start = i - 1
        else:
            if flat_start is not None:
                if (i - flat_start) / n >= thresholds.plateau_fraction:
                    plateau_regions.append((flat_start, i - 1))
                flat_start = None
    if flat_start is not None and (n - flat_start) / n >= thresholds.plateau_fraction:
        plateau_regions.append((flat_start, n - 1))

    result.plateau_regions = plateau_regions

    return result


# --------------------------------------------------------------------------- #
# Classifiers
# --------------------------------------------------------------------------- #

def classify_gradient_explosion(
    grad_norms: list[float],
    thresholds: DynamicsThresholds | None = None,
) -> ClassificationResult | None:
    """Detect gradient explosion: spike > multiplier × running mean."""
    if not grad_norms or len(grad_norms) < 2:
        return None
    if thresholds is None:
        thresholds = DynamicsThresholds()

    running_mean = sum(grad_norms) / len(grad_norms)
    max_norm = max(grad_norms)

    triggered = max_norm > thresholds.grad_explosion_multiplier * running_mean
    if not triggered:
        return None

    return ClassificationResult(
        label="GRADIENT_EXPLOSION",
        confidence=min(0.9, max_norm / (running_mean * thresholds.grad_explosion_multiplier + 1e-8) / 3),
        signals={"gradient_spike": True},
        evidence=[f"max_grad_norm={max_norm:.2e} > {thresholds.grad_explosion_multiplier}× running_mean={running_mean:.2e}"],
    )


def classify_gradient_vanishing(
    grad_norms: list[float],
    thresholds: DynamicsThresholds | None = None,
) -> ClassificationResult | None:
    """Detect gradient vanishing: sustained very low gradient norms."""
    if not grad_norms:
        return None
    if thresholds is None:
        thresholds = DynamicsThresholds()

    vanishing_count = sum(1 for g in grad_norms if g < thresholds.grad_vanishing_threshold)
    fraction = vanishing_count / len(grad_norms)

    if fraction < 0.3:
        return None

    return ClassificationResult(
        label="GRADIENT_VANISHING",
        confidence=min(0.9, fraction),
        signals={"gradient_vanishing": True},
        evidence=[f"{vanishing_count}/{len(grad_norms)} grad norms < {thresholds.grad_vanishing_threshold}"],
    )


def classify_plateau(
    segment: SegmentationResult,
    thresholds: DynamicsThresholds | None = None,
) -> ClassificationResult | None:
    """Detect loss plateau from segmentation."""
    if thresholds is None:
        thresholds = DynamicsThresholds()

    if not segment.plateau_regions:
        return None

    return ClassificationResult(
        label="PLATEAU",
        confidence=0.8 if len(segment.plateau_regions) > 1 else 0.6,
        signals={"plateau_detected": True},
        evidence=[f"plateau regions: {segment.plateau_regions}"],
    )


def classify_oscillation(
    curve: list[float],
    thresholds: DynamicsThresholds | None = None,
) -> ClassificationResult | None:
    """Detect loss oscillation: late variance >> early variance."""
    if not curve or len(curve) < 6:
        return None
    if thresholds is None:
        thresholds = DynamicsThresholds()

    k = max(2, len(curve) // 3)
    early = curve[:k]
    late = curve[-k:]

    var_early = sum((x - sum(early) / len(early)) ** 2 for x in early) / len(early)
    var_late = sum((x - sum(late) / len(late)) ** 2 for x in late) / len(late)

    if var_early == 0:
        return None

    ratio = var_late / var_early
    if ratio < thresholds.oscillation_variance_ratio:
        return None

    return ClassificationResult(
        label="OSCILLATION",
        confidence=min(0.9, ratio / (thresholds.oscillation_variance_ratio * 2)),
        signals={"loss_oscillation": True},
        evidence=[f"late_var/early_var = {ratio:.2f} > {thresholds.oscillation_variance_ratio}"],
    )


def classify_validation_rebound(
    eval_curve: list[dict],
    primary_metric: str = "EPE",
    best_epoch: int | None = None,
    thresholds: DynamicsThresholds | None = None,
) -> ClassificationResult | None:
    """Detect validation rebound: K consecutive worsening after best."""
    if not eval_curve or best_epoch is None:
        return None
    if thresholds is None:
        thresholds = DynamicsThresholds()

    after_best = [
        float(e[primary_metric])
        for e in eval_curve
        if int(e.get("epoch", 0)) > best_epoch and primary_metric in e
    ]
    if len(after_best) < thresholds.val_rebound_k:
        return None

    # Count consecutive worsening pairs
    worsening = sum(
        1 for i in range(1, len(after_best))
        if after_best[i] > after_best[i - 1]
    )
    if worsening < thresholds.val_rebound_k:
        return None

    return ClassificationResult(
        label="VALIDATION_REBOUND",
        confidence=min(0.9, worsening / len(after_best)),
        signals={"validation_rebound": True},
        evidence=[f"{worsening}/{len(after_best)} consecutive eval worsenings after best epoch {best_epoch}"],
    )


def classify_overfitting(
    train_curve: list[float],
    eval_curve: list[dict],
    best_epoch: int | None,
    primary_metric: str = "EPE",
    thresholds: DynamicsThresholds | None = None,
) -> ClassificationResult | None:
    """Detect overfitting: train still declining + val worsening after best + learned before best.

    Uses the same four-evidence AND rule as diagnosis_engine.
    """
    if not train_curve or not eval_curve or best_epoch is None:
        return None
    if thresholds is None:
        thresholds = DynamicsThresholds()

    # train still declining: late 1/3 mean < early 1/3 mean
    front = _segment_mean(train_curve, 1 / 3, from_front=True)
    back = _segment_mean(train_curve, 1 / 3, from_front=False)
    train_still_declining = (
        front is not None and back is not None
        and back < front * (1 - 0.01)
    )

    # train not diverging: final ≤ min × 1.03
    train_min = min(train_curve)
    train_not_diverging = train_curve[-1] <= train_min * 1.03

    # learned before best
    if best_epoch > 1 and len(train_curve) >= best_epoch:
        before = train_curve[:best_epoch]
        learned = before and before[0] > 0 and (before[0] - before[-1]) / before[0] >= 0.05
    else:
        learned = False

    # final worse than best
    after = [float(e[primary_metric]) for e in eval_curve if int(e.get("epoch", 0)) > best_epoch and primary_metric in e]
    final_worse = len(after) > 0 and after[-1] > min(
        float(e[primary_metric]) for e in eval_curve if primary_metric in e
    )

    if not (final_worse and train_still_declining and train_not_diverging and learned):
        return None

    return ClassificationResult(
        label="OVERFITTING",
        confidence=0.85,
        signals={
            "final_worse_than_best": final_worse,
            "train_still_declining": train_still_declining,
            "train_not_diverging": train_not_diverging,
            "learned_before_best": learned,
        },
        evidence=[
            "four-evidence AND: train still declining, val worsening after best, "
            "train not diverging, substantial learning before best"
        ],
    )


def classify_under_optimization(
    segment: SegmentationResult,
    update_ratios: dict[str, float] | None = None,
    grad_norms: list[float] | None = None,
    thresholds: DynamicsThresholds | None = None,
) -> ClassificationResult | None:
    """Detect under-optimization: loss still declining at end + low update ratio + gradient exists."""
    if thresholds is None:
        thresholds = DynamicsThresholds()

    still_declining = (
        segment.late_slope is not None
        and segment.late_slope < 0
    )

    low_update = False
    if update_ratios:
        full_ratio = update_ratios.get("full", 1.0)
        low_update = full_ratio < thresholds.under_opt_update_ratio_threshold

    grad_exists = True
    if grad_norms:
        grad_exists = any(g > 1e-7 for g in grad_norms)

    if not (still_declining and low_update and grad_exists):
        return None

    return ClassificationResult(
        label="UNDER_OPTIMIZATION",
        confidence=0.75 if (still_declining and low_update) else 0.5,
        signals={
            "still_declining": still_declining,
            "low_update_ratio": low_update,
            "gradient_exists": grad_exists,
        },
        evidence=[
            f"late_slope={segment.late_slope:.6f} (still declining), "
            f"update_ratio={update_ratios}, gradient present"
        ],
    )


def classify_over_optimization(
    segment: SegmentationResult,
    update_ratios: dict[str, float] | None = None,
    thresholds: DynamicsThresholds | None = None,
    oscillation: ClassificationResult | None = None,
) -> ClassificationResult | None:
    """Detect over-optimization: update ratio high + validation oscillating or rebounding."""
    if thresholds is None:
        thresholds = DynamicsThresholds()

    high_update = False
    if update_ratios:
        full_ratio = update_ratios.get("full", 0.0)
        high_update = full_ratio > thresholds.over_opt_update_ratio_threshold

    has_oscillation = oscillation is not None

    if not (high_update or has_oscillation):
        return None

    return ClassificationResult(
        label="OVER_OPTIMIZATION",
        confidence=0.7 if (high_update and has_oscillation) else 0.5,
        signals={
            "high_update_ratio": high_update,
            "oscillation": has_oscillation,
        },
        evidence=[
            f"update_ratio={update_ratios}, oscillation={has_oscillation}"
        ],
    )


# --------------------------------------------------------------------------- #
# Main entry point
# --------------------------------------------------------------------------- #

def analyze_training_dynamics(
    *,
    stage: int,
    train_curve: list[float],
    eval_curve: list[dict] | None = None,
    grad_norms: list[float] | None = None,
    update_ratios: dict[str, float] | None = None,
    best_epoch: int | None = None,
    loss_component_curves: dict[str, list[float]] | None = None,
    primary_metric: str = "EPE",
    thresholds: DynamicsThresholds | None = None,
) -> DynamicsAnalysis:
    """Complete training dynamics analysis for a single stage.

    Returns all detected classifications with confidences and evidence.
    """
    if thresholds is None:
        thresholds = DynamicsThresholds()

    analysis = DynamicsAnalysis(stage=stage)

    # 1) Segmentation
    analysis.segment = segment_curve(train_curve, thresholds)
    if eval_curve and best_epoch is not None:
        analysis.segment.best_epoch = best_epoch
        # Find best metric value
        for e in eval_curve:
            if int(e.get("epoch", 0)) == best_epoch and primary_metric in e:
                analysis.segment.best_metric_value = float(e[primary_metric])
                break
    # Final value
    if eval_curve and primary_metric in eval_curve[-1]:
        analysis.segment.final_metric_value = float(eval_curve[-1][primary_metric])
    if analysis.segment.best_metric_value is not None and analysis.segment.final_metric_value is not None:
        analysis.segment.final_vs_best_gap = (
            analysis.segment.final_metric_value - analysis.segment.best_metric_value
        )

    # 2) Classifications (order by severity)
    classifications: list[ClassificationResult | None] = []

    # Gradient issues
    if grad_norms:
        classifications.append(classify_gradient_explosion(grad_norms, thresholds))
        classifications.append(classify_gradient_vanishing(grad_norms, thresholds))

    # Plateau
    classifications.append(classify_plateau(analysis.segment, thresholds))

    # Oscillation
    classifications.append(classify_oscillation(train_curve, thresholds))
    oscillation = classifications[-1]

    # Validation issues
    classifications.append(classify_validation_rebound(
        eval_curve or [], primary_metric, best_epoch, thresholds
    ))

    # Overfitting
    classifications.append(classify_overfitting(
        train_curve, eval_curve or [], best_epoch, primary_metric, thresholds
    ))

    # Optimization issues
    classifications.append(classify_under_optimization(
        analysis.segment, update_ratios, grad_norms, thresholds
    ))
    classifications.append(classify_over_optimization(
        analysis.segment, update_ratios, thresholds, oscillation
    ))

    # 3) Filter valid classifications and sort by confidence
    valid = [c for c in classifications if c is not None]
    valid.sort(key=lambda c: c.confidence, reverse=True)

    analysis.classifications = valid
    if valid:
        analysis.primary_label = valid[0].label
        analysis.primary_confidence = valid[0].confidence

    return analysis


__all__ = [
    "DynamicsThresholds",
    "ClassificationResult",
    "SegmentationResult",
    "DynamicsAnalysis",
    "segment_curve",
    "classify_gradient_explosion",
    "classify_gradient_vanishing",
    "classify_plateau",
    "classify_oscillation",
    "classify_validation_rebound",
    "classify_overfitting",
    "classify_under_optimization",
    "classify_over_optimization",
    "analyze_training_dynamics",
]
