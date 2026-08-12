"""M7: stage_analyzer — NH_ILT multi-stage diagnostic analysis.

NH_ILT is a three-stage system:
  Stage 1: NN1 (AmplitudeNet) — amplitude prediction from layout
  Stage 2: NN2 (PhaseNet) — phase/field prediction
  Stage 3: Joint optimization with lithography simulation

This module analyzes each stage separately and computes cross-stage
error propagation to identify the true bottleneck.
"""

from __future__ import annotations

from dataclasses import dataclass, field


# --------------------------------------------------------------------------- #
# Result types
# --------------------------------------------------------------------------- #

@dataclass
class Stage1Diagnosis:
    """Stage 1 (AmplitudeNet) diagnosis."""
    amp_l2_final: float | None = None
    amp_l1_final: float | None = None
    amp_l2_trajectory: list[float] = field(default_factory=list)
    amp_l1_trajectory: list[float] = field(default_factory=list)
    # Whether NN1 accurately recovers the target amplitude
    amplitude_quality: str = "UNKNOWN"  # GOOD / ADEQUATE / POOR
    # Spatial error breakdown (if available)
    dense_pattern_error: float | None = None
    isolated_pattern_error: float | None = None
    # Bottleneck assessment
    is_bottleneck: bool = False
    evidence: list[str] = field(default_factory=list)


@dataclass
class Stage2Diagnosis:
    """Stage 2 (PhaseNet) diagnosis."""
    phase_loss_final: float | None = None
    phase_loss_trajectory: list[float] = field(default_factory=list)
    phase_cosine_similarity: float | None = None  # cosine similarity to target field
    # Amplitude-weighted diagnostics: low-amplitude regions matter less physically
    amp_weighted_phase_error: float | None = None
    low_amp_region_error: float | None = None
    high_amp_region_error: float | None = None
    phase_quality: str = "UNKNOWN"
    is_bottleneck: bool = False
    evidence: list[str] = field(default_factory=list)


@dataclass
class Stage3Diagnosis:
    """Stage 3 (Joint optimization) diagnosis."""
    # Per-loss-term trajectories
    loss_l2_trajectory: list[float] = field(default_factory=list)
    loss_pvb_trajectory: list[float] = field(default_factory=list)
    loss_edge_trajectory: list[float] = field(default_factory=list)
    loss_bin_trajectory: list[float] = field(default_factory=list)
    loss_field_trajectory: list[float] = field(default_factory=list)

    # Mask statistics (if available)
    mask_binary_fraction_final: float | None = None
    mask_gray_fraction_final: float | None = None
    mask_entropy_final: float | None = None

    # Binarization effectiveness
    binarization_saturated: bool = False  # mask already binary, beta increase won't help
    binarization_evidence: str = ""

    # Printability metrics
    printability_quality: str = "UNKNOWN"  # GOOD / ADEQUATE / POOR
    validation_epe_trajectory: list[float] = field(default_factory=list)

    # Optimization dynamics summary
    optimization_sufficient: bool | None = None
    optimization_evidence: list[str] = field(default_factory=list)

    is_bottleneck: bool = False
    is_primary_bottleneck: bool = False
    evidence: list[str] = field(default_factory=list)


@dataclass
class ErrorPropagation:
    """Cross-stage error propagation analysis.

    Traces error from NN1 → NN2 → Holography → Binarization → Lithography → EPE.
    """
    nn1_amplitude_error: float | None = None  # % contribution to final EPE
    nn2_phase_error: float | None = None
    holography_error: float | None = None
    binarization_error: float | None = None
    lithography_error: float | None = None

    primary_bottleneck: str = "UNKNOWN"  # NN1 / NN2 / HOLOGRAPHY / BINARIZATION / S3_OPT / UNKNOWN
    bottleneck_confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)


@dataclass
class MultiStageDiagnosis:
    """Complete multi-stage diagnosis for one experiment."""
    experiment_id: str
    stage1: Stage1Diagnosis = field(default_factory=Stage1Diagnosis)
    stage2: Stage2Diagnosis = field(default_factory=Stage2Diagnosis)
    stage3: Stage3Diagnosis = field(default_factory=Stage3Diagnosis)
    error_propagation: ErrorPropagation = field(default_factory=ErrorPropagation)
    primary_bottleneck: str = "UNKNOWN"
    # Aggregate assessment
    summary: str = ""
    recommendations: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Analysis functions
# --------------------------------------------------------------------------- #

def diagnose_stage1(
    *,
    amp_l2_curve: list[float] | None = None,
    amp_l1_curve: list[float] | None = None,
    amp_l2_final: float | None = None,
    amp_l1_final: float | None = None,
    amp_norm: float | None = None,
) -> Stage1Diagnosis:
    """Diagnose Stage 1 (AmplitudeNet) quality."""
    d = Stage1Diagnosis()

    if amp_l2_curve:
        d.amp_l2_trajectory = list(amp_l2_curve)
    if amp_l1_curve:
        d.amp_l1_trajectory = list(amp_l1_curve)
    d.amp_l2_final = amp_l2_final
    d.amp_l1_final = amp_l1_final

    if amp_l2_final is not None:
        if amp_l2_final < 1e-4:
            d.amplitude_quality = "GOOD"
            d.evidence.append(f"amp_l2={amp_l2_final:.6f} — very low amplitude error")
        elif amp_l2_final < 5e-4:
            d.amplitude_quality = "ADEQUATE"
            d.evidence.append(f"amp_l2={amp_l2_final:.6f} — moderate amplitude error")
        else:
            d.amplitude_quality = "POOR"
            d.evidence.append(f"amp_l2={amp_l2_final:.6f} — high amplitude error, NN1 is a likely bottleneck")

    if amp_norm is not None and amp_norm > 0.2:
        d.evidence.append(f"amp_norm={amp_norm:.4f} — amplitude norm high, check normalization")

    return d


def diagnose_stage2(
    *,
    phase_loss_curve: list[float] | None = None,
    phase_loss_final: float | None = None,
) -> Stage2Diagnosis:
    """Diagnose Stage 2 (PhaseNet) quality."""
    d = Stage2Diagnosis()

    if phase_loss_curve:
        d.phase_loss_trajectory = list(phase_loss_curve)
    d.phase_loss_final = phase_loss_final

    if phase_loss_final is not None:
        if phase_loss_final < 1e-4:
            d.phase_quality = "GOOD"
            d.evidence.append(f"phase_loss={phase_loss_final:.6f} — low phase error")
        elif phase_loss_final < 5e-4:
            d.phase_quality = "ADEQUATE"
            d.evidence.append(f"phase_loss={phase_loss_final:.6f} — moderate phase error")
        else:
            d.phase_quality = "POOR"
            d.is_bottleneck = True
            d.evidence.append(f"phase_loss={phase_loss_final:.6f} — high phase error, NN2 is a likely bottleneck")

    return d


def diagnose_stage3(
    *,
    loss_components: dict[str, list[float]] | None = None,
    eval_epe_curve: list[float] | None = None,
    mask_binary_fraction: float | None = None,
    mask_gray_fraction: float | None = None,
    mask_entropy: float | None = None,
    gradient_data_available: bool = False,
    update_ratio_available: bool = False,
) -> Stage3Diagnosis:
    """Diagnose Stage 3 (Joint optimization) quality."""
    d = Stage3Diagnosis()

    if loss_components:
        d.loss_l2_trajectory = loss_components.get("l2", [])
        d.loss_pvb_trajectory = loss_components.get("pvb", [])
        d.loss_edge_trajectory = loss_components.get("edge", [])
        d.loss_bin_trajectory = loss_components.get("bin", [])
        d.loss_field_trajectory = loss_components.get("field", [])

    if eval_epe_curve:
        d.validation_epe_trajectory = list(eval_epe_curve)

    d.mask_binary_fraction_final = mask_binary_fraction
    d.mask_gray_fraction_final = mask_gray_fraction
    d.mask_entropy_final = mask_entropy

    # Binarization saturation check
    if mask_gray_fraction is not None and mask_binary_fraction is not None:
        if mask_binary_fraction > 0.95 and mask_gray_fraction < 0.05:
            d.binarization_saturated = True
            d.binarization_evidence = (
                f"mask is already highly binary (binary_frac={mask_binary_fraction:.3f}, "
                f"gray_frac={mask_gray_fraction:.3f}) — increasing beta won't help"
            )
        elif mask_gray_fraction > 0.15:
            d.binarization_evidence = (
                f"mask has significant gray pixels (gray_frac={mask_gray_fraction:.3f}) — "
                f"binarization is incomplete, increasing beta may help"
            )

    # Printability quality
    if eval_epe_curve:
        final_epe = eval_epe_curve[-1]
        best_epe = min(eval_epe_curve)
        if final_epe < 5.0:
            d.printability_quality = "GOOD"
        elif final_epe < 8.0:
            d.printability_quality = "ADEQUATE"
        else:
            d.printability_quality = "POOR"

        if final_epe > best_epe * 1.02:
            d.evidence.append(f"EPE degraded from best: {best_epe:.1f} → {final_epe:.1f}")

    # Optimization assessment
    if gradient_data_available and not update_ratio_available:
        d.optimization_evidence.append("gradient data available but no update ratio — can't assess optimization sufficiency")
    elif not gradient_data_available:
        d.optimization_evidence.append("no gradient or update ratio data — can't assess S3 optimization dynamics")

    return d


def analyze_error_propagation(
    *,
    stage1: Stage1Diagnosis,
    stage2: Stage2Diagnosis,
    stage3: Stage3Diagnosis,
    stage_transitions: list[dict] | None = None,
) -> ErrorPropagation:
    """Analyze cross-stage error propagation to identify the primary bottleneck.

    Uses available telemetry to determine which stage contributes most to final EPE.
    """
    ep = ErrorPropagation()

    # Determine bottleneck from stage diagnoses
    bottlenecks: list[tuple[str, float]] = []

    if stage1.amplitude_quality == "POOR":
        bottlenecks.append(("NN1", 0.8))
    elif stage1.amplitude_quality == "ADEQUATE":
        bottlenecks.append(("NN1", 0.4))

    if stage2.phase_quality == "POOR":
        bottlenecks.append(("NN2", 0.8))
    elif stage2.phase_quality == "ADEQUATE":
        bottlenecks.append(("NN2", 0.4))

    if stage3.printability_quality == "POOR":
        bottlenecks.append(("S3_OPT", 0.7))
    elif stage3.binarization_saturated is False and stage3.mask_gray_fraction_final is not None and stage3.mask_gray_fraction_final > 0.1:
        bottlenecks.append(("BINARIZATION", 0.6))

    if not bottlenecks and stage3.printability_quality == "ADEQUATE":
        bottlenecks.append(("S3_OPT", 0.3))

    if not bottlenecks:
        ep.primary_bottleneck = "UNKNOWN"
        ep.bottleneck_confidence = 0.0
        ep.evidence.append("insufficient stage-level telemetry for bottleneck identification")
    else:
        bottlenecks.sort(key=lambda x: x[1], reverse=True)
        ep.primary_bottleneck = bottlenecks[0][0]
        ep.bottleneck_confidence = bottlenecks[0][1]
        ep.evidence.append(f"primary bottleneck: {ep.primary_bottleneck} (confidence={ep.bottleneck_confidence})")

    # Stage transition analysis
    if stage_transitions:
        for st in stage_transitions:
            ep.evidence.append(
                f"S{st.get('from_stage')}→S{st.get('to_stage')}: "
                f"metrics={st.get('metrics', {})}"
            )

    return ep


def diagnose_all_stages(
    *,
    experiment_id: str,
    envelope: dict | None = None,
) -> MultiStageDiagnosis:
    """Complete multi-stage diagnosis from evidence envelope."""
    envelope = envelope or {}
    msd = MultiStageDiagnosis(experiment_id=experiment_id)

    # Stage 1: use amp_l2/amp_l1 from training curves
    stage1_curves = (envelope.get("loss_component_curves") or {}).get("1", {})
    msd.stage1 = diagnose_stage1(
        amp_l2_curve=stage1_curves.get("amp_l2"),
        amp_l1_curve=stage1_curves.get("amp_l1"),
        amp_l2_final=stage1_curves.get("amp_l2", [None])[-1] if stage1_curves.get("amp_l2") else None,
    )

    # Stage 2
    stage2_curves = (envelope.get("loss_component_curves") or {}).get("2", {})
    msd.stage2 = diagnose_stage2(
        phase_loss_curve=stage2_curves.get("phase_loss"),
        phase_loss_final=stage2_curves.get("phase_loss", [None])[-1] if stage2_curves.get("phase_loss") else None,
    )

    # Stage 3
    stage3_curves = (envelope.get("loss_component_curves") or {}).get("3", {})
    eval_metric_curve = envelope.get("eval_metric_curve") or []
    epe_curve = [float(e.get("EPE", 0)) for e in eval_metric_curve if "EPE" in e]

    mask_stats = (envelope.get("mask_statistics") or {}).get("3", {})
    mask_final = mask_stats if isinstance(mask_stats, dict) else None

    msd.stage3 = diagnose_stage3(
        loss_components=stage3_curves,
        eval_epe_curve=epe_curve,
        mask_binary_fraction=mask_final.get("binary_fraction") if mask_final else None,
        mask_gray_fraction=mask_final.get("gray_fraction") if mask_final else None,
        mask_entropy=mask_final.get("entropy") if mask_final else None,
        gradient_data_available=bool(envelope.get("gradient_norms")),
        update_ratio_available=bool(envelope.get("update_ratios")),
    )

    # Error propagation
    msd.error_propagation = analyze_error_propagation(
        stage1=msd.stage1,
        stage2=msd.stage2,
        stage3=msd.stage3,
        stage_transitions=envelope.get("stage_transitions"),
    )
    msd.primary_bottleneck = msd.error_propagation.primary_bottleneck

    # Summary
    parts = [f"Stage 1 (NN1): {msd.stage1.amplitude_quality}"]
    parts.append(f"Stage 2 (NN2): {msd.stage2.phase_quality}")
    parts.append(f"Stage 3 (S3): {msd.stage3.printability_quality}")
    parts.append(f"Primary bottleneck: {msd.primary_bottleneck}")
    msd.summary = "; ".join(parts)

    # Recommendations
    if msd.primary_bottleneck == "NN1":
        msd.recommendations.append("improve NN1 amplitude prediction accuracy or architecture")
    if msd.primary_bottleneck == "NN2":
        msd.recommendations.append("improve NN2 phase prediction quality")
    if msd.primary_bottleneck == "BINARIZATION":
        msd.recommendations.append("increase beta schedule or improve binarization loss")
    if msd.primary_bottleneck == "S3_OPT":
        msd.recommendations.append("improve S3 optimization: LR, epochs, loss weights")

    return msd


__all__ = [
    "Stage1Diagnosis",
    "Stage2Diagnosis",
    "Stage3Diagnosis",
    "ErrorPropagation",
    "MultiStageDiagnosis",
    "diagnose_stage1",
    "diagnose_stage2",
    "diagnose_stage3",
    "analyze_error_propagation",
    "diagnose_all_stages",
]
