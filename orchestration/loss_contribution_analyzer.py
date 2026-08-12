"""M7: loss_contribution_analyzer — Multi-term loss dynamics analysis.

For L = Σ_i w_i * L_i, this module computes:

  - raw_loss_i, weighted_loss_i = w_i * L_i
  - relative_contribution_i = |w_i*L_i| / Σ_j |w_j*L_j|
  - Which term dominates numerically
  - Which term declines fastest/slowest
  - Which term correlates with EPE improvement (Pearson/Spearman)
  - Loss competition detection
  - Loss-metric alignment

Key principle:
  L_total decreasing does NOT mean L_EPE-related decreasing.
  A cheap-to-optimize term may dominate the total while the EPE-critical
  term stagnates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


# --------------------------------------------------------------------------- #
# Result types
# --------------------------------------------------------------------------- #

@dataclass
class TermContribution:
    """Contribution analysis for a single loss term."""
    term: str
    weight: float
    raw_mean: float
    weighted_mean: float
    contribution_fraction: float  # C_i = |w_i*L_i| / Σ |w_j*L_j|
    trend_slope: float  # per-epoch change (negative = decreasing)
    # Correlation with primary metric (EPE)
    correlation_with_epe: float | None = None  # Pearson r
    correlation_pvalue: float | None = None


@dataclass
class LossCompetition:
    """Loss competition: one term improves while another degrades."""
    improving_term: str
    degrading_term: str
    correlation: float  # negative correlation between the two terms
    confidence: float


@dataclass
class LossMetricAlignment:
    """Alignment between a loss term and the primary metric."""
    loss_term: str
    loss_correlation_with_metric: float  # Pearson r
    metric: str
    direction: str  # "aligned" (same direction) / "misaligned" / "uncorrelated"
    evidence: str


@dataclass
class LossAnalysis:
    """Complete loss contribution analysis."""
    stage: int
    terms: list[TermContribution] = field(default_factory=list)
    dominant_term: str | None = None
    fastest_declining: str | None = None
    slowest_declining: str | None = None
    saturated_terms: list[str] = field(default_factory=list)
    competitions: list[LossCompetition] = field(default_factory=list)
    metric_alignments: list[LossMetricAlignment] = field(default_factory=list)
    primary_misalignment: bool = False  # True if primary loss NOT aligned with metric


# --------------------------------------------------------------------------- #
# Analysis functions
# --------------------------------------------------------------------------- #


def _pearson_r(x: list[float], y: list[float]) -> float | None:
    """Pearson correlation coefficient."""
    n = len(x)
    if n < 3 or len(y) != n:
        return None
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    num = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y))
    den_x = math.sqrt(sum((xi - mean_x) ** 2 for xi in x))
    den_y = math.sqrt(sum((yi - mean_y) ** 2 for yi in y))
    if den_x == 0 or den_y == 0:
        return None
    return num / (den_x * den_y)


def _compute_slope(curve: list[float]) -> float:
    """Linear slope per index (negative = decreasing)."""
    if len(curve) < 2:
        return 0.0
    return (curve[-1] - curve[0]) / (len(curve) - 1)


def analyze_loss_contributions(
    *,
    stage: int,
    loss_curves: dict[str, list[float]],  # term_name -> raw loss per epoch
    weights: dict[str, float],  # term_name -> weight
    eval_metric_curve: list[dict] | None = None,
    primary_metric: str = "EPE",
    imbalance_threshold: float = 0.70,
) -> LossAnalysis:
    """Analyze multi-term loss dynamics.

    Parameters:
      stage: Stage number (1/2/3)
      loss_curves: {term_name: [loss_per_epoch]}
      weights: {term_name: weight_multiplier}
      eval_metric_curve: [{epoch, L2, PVB, EPE}, ...]
      primary_metric: Metric to align against (default EPE)
      imbalance_threshold: Threshold for term dominance detection
    """
    analysis = LossAnalysis(stage=stage)

    if not loss_curves:
        return analysis

    # Compute per-term analysis
    all_weighted = {}  # term -> [weighted loss per epoch]
    total_weighted_per_epoch = []  # sum of all weighted losses per epoch

    n_epochs = max(len(curve) for curve in loss_curves.values())

    for epoch_idx in range(n_epochs):
        epoch_total = 0.0
        epoch_weighted = {}
        for term, curve in loss_curves.items():
            val = curve[min(epoch_idx, len(curve) - 1)]
            w = weights.get(term, 1.0)
            weighted = abs(w * val)
            epoch_weighted[term] = weighted
            epoch_total += weighted
            if term not in all_weighted:
                all_weighted[term] = []
            all_weighted[term].append(weighted)
        total_weighted_per_epoch.append(epoch_total)

    # Build term contributions
    for term, raw_curve in loss_curves.items():
        w = weights.get(term, 1.0)
        raw_mean = sum(raw_curve) / len(raw_curve) if raw_curve else 0.0
        weighted_vals = all_weighted.get(term, [])
        weighted_mean = sum(weighted_vals) / len(weighted_vals) if weighted_vals else 0.0
        # Contribution: mean of per-epoch contribution fractions
        contribs = []
        for i, wv in enumerate(weighted_vals):
            total = total_weighted_per_epoch[min(i, len(total_weighted_per_epoch) - 1)]
            if total > 0:
                contribs.append(wv / total)
        contrib = sum(contribs) / len(contribs) if contribs else 0.0

        trend = _compute_slope(raw_curve)

        # Correlation with primary metric
        epe_corr = None
        if eval_metric_curve and raw_curve:
            epe_vals = [
                float(e[primary_metric])
                for e in eval_metric_curve
                if primary_metric in e
            ]
            if epe_vals:
                # Align lengths
                min_len = min(len(raw_curve), len(epe_vals))
                epe_corr = _pearson_r(raw_curve[:min_len], epe_vals[:min_len])

        analysis.terms.append(TermContribution(
            term=term,
            weight=w,
            raw_mean=raw_mean,
            weighted_mean=weighted_mean,
            contribution_fraction=contrib,
            trend_slope=trend,
            correlation_with_epe=epe_corr,
        ))

    # Dominant term
    if analysis.terms:
        analysis.terms.sort(key=lambda t: t.contribution_fraction, reverse=True)
        if analysis.terms[0].contribution_fraction >= imbalance_threshold:
            analysis.dominant_term = analysis.terms[0].term

        # Fastest/slowest declining (by slope, more negative = faster)
        sorted_by_slope = sorted(analysis.terms, key=lambda t: t.trend_slope)
        analysis.fastest_declining = sorted_by_slope[0].term
        analysis.slowest_declining = sorted_by_slope[-1].term

        # Saturated terms: slope near zero while others still declining
        for t in analysis.terms:
            if abs(t.trend_slope) < 1e-6 and t.contribution_fraction > 0.1:
                analysis.saturated_terms.append(t.term)

    # Loss competition detection: check pairwise negative correlations between term trajectories
    if len(loss_curves) >= 2:
        terms_list = list(loss_curves.keys())
        for i in range(len(terms_list)):
            for j in range(i + 1, len(terms_list)):
                t1, t2 = terms_list[i], terms_list[j]
                c1, c2 = loss_curves[t1], loss_curves[t2]
                min_len = min(len(c1), len(c2))
                if min_len >= 3:
                    r = _pearson_r(c1[:min_len], c2[:min_len])
                    if r is not None and r < -0.3:  # negative correlation = competition
                        # Determine which is improving and which degrading
                        s1, s2 = _compute_slope(c1), _compute_slope(c2)
                        improving = t1 if s1 < s2 else t2
                        degrading = t2 if s1 < s2 else t1
                        analysis.competitions.append(LossCompetition(
                            improving_term=improving,
                            degrading_term=degrading,
                            correlation=r,
                            confidence=min(0.9, abs(r)),
                        ))

    # Loss-metric alignment
    if eval_metric_curve:
        for t in analysis.terms:
            if t.correlation_with_epe is not None:
                abs_corr = abs(t.correlation_with_epe)
                if abs_corr > 0.5:
                    direction = "aligned" if t.correlation_with_epe > 0 else "misaligned"
                else:
                    direction = "uncorrelated"
                analysis.metric_alignments.append(LossMetricAlignment(
                    loss_term=t.term,
                    loss_correlation_with_metric=t.correlation_with_epe,
                    metric=primary_metric,
                    direction=direction,
                    evidence=(
                        f"{t.term} vs {primary_metric}: r={t.correlation_with_epe:.3f} "
                        f"({direction})"
                    ),
                ))

    # Primary misalignment: check if the dominant loss term is misaligned
    if analysis.dominant_term:
        for ma in analysis.metric_alignments:
            if ma.loss_term == analysis.dominant_term and ma.direction == "misaligned":
                analysis.primary_misalignment = True
                break

    return analysis


# --------------------------------------------------------------------------- #
# Multi-stage analysis
# --------------------------------------------------------------------------- #

def analyze_all_stages(
    stage_losses: dict[int, dict[str, list[float]]],
    stage_weights: dict[int, dict[str, float]],
    eval_metric_curve: list[dict] | None = None,
    primary_metric: str = "EPE",
) -> dict[int, LossAnalysis]:
    """Analyze loss contributions across all stages."""
    return {
        stage: analyze_loss_contributions(
            stage=stage,
            loss_curves=curves,
            weights=stage_weights.get(stage, {}),
            eval_metric_curve=eval_metric_curve if stage == max(stage_losses.keys()) else None,
            primary_metric=primary_metric,
        )
        for stage, curves in stage_losses.items()
    }


__all__ = [
    "TermContribution",
    "LossCompetition",
    "LossMetricAlignment",
    "LossAnalysis",
    "analyze_loss_contributions",
    "analyze_all_stages",
    "_pearson_r",
]
