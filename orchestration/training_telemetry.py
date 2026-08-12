"""M7: training_telemetry — Structured training dynamics data layer.

Three-level telemetry system (PRD §4.3 M7, Diagnostics Spec):

  Level 0 (Always On — zero measurable overhead):
    - Per-step: step, epoch, stage, lr, total_loss, loss_components{raw, weighted, contribution}, wall_time
    - Parsed from existing training log output; no code changes needed

  Level 1 (Standard Diagnostic — low overhead, per-epoch sampling):
    - grad_norm_global, grad_norm_by_network{nn1, nn2}, update_to_weight_ratio{nn1, nn2, full}
    - mask_statistics{mean, binary_fraction, entropy, gray_fraction, edge_density}
    - activation_stats{mean, std, dead_fraction} (probe layers only)

  Level 2 (Deep Diagnostic — configurable, sparse sampling):
    - grad_norm_per_loss{l2, pvb, edge, bin, field}
    - gradient_cosine{loss_i, loss_j} for conflict analysis
    - oracle_substitution metrics (diagnostic mode only)

Design constraints:
  - All telemetry is backward compatible: missing → INSUFFICIENT_DIAGNOSTIC_EVIDENCE, not crash
  - Sparse sampling: gradient diagnostics at epoch boundaries + every N% of training
  - Deep telemetry (L2) disabled by default; activation conditions documented
"""

from __future__ import annotations

from dataclasses import dataclass, field as _dc_field
from pathlib import Path
from typing import Any


# --------------------------------------------------------------------------- #
# Telemetry data classes
# --------------------------------------------------------------------------- #


@dataclass
class LossComponents:
    """Per-step loss decomposition (Level 0)."""
    total: float
    l2: float | None = None
    pvb: float | None = None
    edge: float | None = None
    bin: float | None = None
    field_loss: float | None = None
    # Weighted and contribution are computed, not raw
    weighted: dict[str, float] = _dc_field(default_factory=dict)
    contributions: dict[str, float] = _dc_field(default_factory=dict)  # C_i = |w_i*L_i| / sum


@dataclass
class GradientNormSnapshot:
    """Per-network gradient norms (Level 1)."""
    global_norm: float
    nn1_norm: float | None = None  # AmplitudeNet
    nn2_norm: float | None = None  # PhaseNet


@dataclass
class PerLossGradientNorms:
    """Per-loss-term gradient norms (Level 2)."""
    l2: float | None = None
    pvb: float | None = None
    edge: float | None = None
    bin: float | None = None
    field_loss: float | None = None
    # Normalized contributions: G_i = |w_i * ∇L_i| / sum_j |w_j * ∇L_j|
    contributions: dict[str, float] = _dc_field(default_factory=dict)


@dataclass
class GradientConflict:
    """Cosine similarity between two loss term gradients (Level 2)."""
    pair: tuple[str, str]
    cosine: float  # cos > 0: cooperative; cos ≈ 0: independent; cos < 0: conflicting


@dataclass
class UpdateRatio:
    """Update-to-weight ratio R = |Δθ| / (|θ| + ε) (Level 1)."""
    nn1: float | None = None
    nn2: float | None = None
    full: float | None = None


@dataclass
class MaskStatistics:
    """Mask distribution statistics (Level 1)."""
    mean: float
    binary_fraction: float  # fraction of pixels near 0 or 1
    entropy: float
    gray_fraction: float  # fraction of pixels in (0.1, 0.9)
    edge_density: float | None = None


@dataclass
class ActivationStats:
    """Probe layer activation statistics (Level 1)."""
    layer: str
    mean: float
    std: float
    dead_fraction: float  # fraction of near-zero activations


@dataclass
class NumericalHealth:
    """Training numerical health check (Level 0)."""
    nan_count: int = 0
    inf_count: int = 0
    grad_clip_count: int = 0
    loss_spike_count: int = 0
    oom: bool = False
    peak_memory_gb: float = 0.0


@dataclass
class StageTransition:
    """Metrics at stage boundary for error propagation analysis."""
    from_stage: int
    to_stage: int
    metrics: dict[str, float] = _dc_field(default_factory=dict)


@dataclass
class TelemetrySample:
    """A single telemetry data point (bundled for a given step/epoch)."""
    step: int
    epoch: int
    stage: int
    lr: float
    loss: LossComponents
    wall_time_s: float
    # Level 1 (optional)
    grad_norm: GradientNormSnapshot | None = None
    update_ratio: UpdateRatio | None = None
    mask_stats: MaskStatistics | None = None
    activation_stats: list[ActivationStats] = _dc_field(default_factory=list)
    # Level 2 (optional)
    per_loss_grads: PerLossGradientNorms | None = None
    gradient_conflicts: list[GradientConflict] = _dc_field(default_factory=list)


@dataclass
class ExperimentTelemetry:
    """Complete telemetry record for one experiment."""
    experiment_id: str
    seed: int | None = None
    stages: dict[int, list[TelemetrySample]] = _dc_field(default_factory=dict)
    stage_transitions: list[StageTransition] = _dc_field(default_factory=list)
    numerical_health: NumericalHealth = _dc_field(default_factory=NumericalHealth)
    best_epoch: int | None = None
    best_step: int | None = None
    best_metric: dict[str, float] = _dc_field(default_factory=dict)
    epochs: int | None = None
    telemetry_level: int = 0  # 0/1/2


# --------------------------------------------------------------------------- #
# Telemetry config
# --------------------------------------------------------------------------- #

@dataclass
class TelemetryConfig:
    """Configurable telemetry sampling parameters."""
    # Level 0: always on
    level0_enabled: bool = True

    # Level 1: standard diagnostic
    level1_enabled: bool = True
    level1_sample_every_n_steps: int = 50  # sample gradient/update every N steps
    level1_sample_epoch_boundary: bool = True  # always sample at epoch start/end
    level1_sample_pct_boundaries: list[float] = _dc_field(
        default_factory=lambda: [0.25, 0.50, 0.75]
    )  # sample at these fractions of training

    # Level 2: deep diagnostic (expensive)
    level2_enabled: bool = False
    level2_activation_conditions: list[str] = _dc_field(default_factory=lambda: [
        "mechanism_unclear",
        "architecture_decision",
        "loss_redesign",
        "major_anomaly",
        "gradient_conflict_suspected",
    ])
    level2_sample_every_n_steps: int = 200  # per-loss gradients are expensive

    @classmethod
    def for_phase(cls, phase: str) -> "TelemetryConfig":
        """Get recommended telemetry config for a given research phase."""
        cfg = cls()
        if phase in ("P0",):
            cfg.level1_enabled = True
            cfg.level2_enabled = True  # P0 diagnosis needs deep data
        elif phase in ("P1", "P2", "P3"):
            cfg.level1_enabled = True
            cfg.level2_enabled = False  # standard phases — L2 on demand only
        elif phase in ("P4",):
            cfg.level1_enabled = True  # HPO: standard telemetry, no deep
        elif phase in ("P5",):
            cfg.level1_enabled = False  # verification: only final metrics
        return cfg


# --------------------------------------------------------------------------- #
# Telemetry builder from parsed data
# --------------------------------------------------------------------------- #


def build_telemetry_from_envelope(
    experiment_id: str,
    envelope: dict[str, Any],
    seed: int | None = None,
) -> ExperimentTelemetry:
    """Build ExperimentTelemetry from an existing evidence envelope.

    This reconstructs whatever telemetry was recorded — it does NOT fabricate
    data that wasn't actually collected.
    """
    telemetry = ExperimentTelemetry(
        experiment_id=experiment_id,
        seed=seed,
        epochs=envelope.get("epochs"),
        telemetry_level=0,
    )

    # Best checkpoint info
    if envelope.get("best_epoch_info"):
        bei = envelope["best_epoch_info"]
        telemetry.best_epoch = bei.get("epoch")
        telemetry.best_step = bei.get("step")
        telemetry.best_metric = bei.get("metric", {})

    # Numerical health
    nh = envelope.get("numerical_health")
    if nh:
        telemetry.numerical_health = NumericalHealth(
            nan_count=nh.get("nan_count", 0),
            inf_count=nh.get("inf_count", 0),
            grad_clip_count=nh.get("grad_clip_count", 0),
            loss_spike_count=nh.get("loss_spike_count", 0),
            oom=nh.get("oom", False),
            peak_memory_gb=nh.get("peak_memory_gb", 0.0),
        )

    # Stage transitions
    for st in envelope.get("stage_transitions") or []:
        telemetry.stage_transitions.append(StageTransition(
            from_stage=st.get("from_stage", 0),
            to_stage=st.get("to_stage", 0),
            metrics=st.get("metrics", {}),
        ))

    # Determine level from what's available
    if envelope.get("gradient_norms"):
        telemetry.telemetry_level = 1
    if envelope.get("per_loss_gradients"):
        telemetry.telemetry_level = 2

    return telemetry


def telemetry_available(telemetry: ExperimentTelemetry | None) -> bool:
    """Check whether ANY telemetry beyond final metrics is available."""
    if telemetry is None:
        return False
    if telemetry.telemetry_level < 0:
        return False
    # Level 0 at minimum needs loss trajectory or stage data
    has_data = bool(telemetry.stages or telemetry.stage_transitions)
    return has_data


def telemetry_sufficient_for_mechanism(telemetry: ExperimentTelemetry | None) -> bool:
    """Check whether telemetry is sufficient to support a mechanism hypothesis.

    Requires at minimum Level 1 telemetry (gradient norms + update ratios).
    """
    if telemetry is None:
        return False
    return telemetry.telemetry_level >= 1


__all__ = [
    "LossComponents",
    "GradientNormSnapshot",
    "PerLossGradientNorms",
    "GradientConflict",
    "UpdateRatio",
    "MaskStatistics",
    "ActivationStats",
    "NumericalHealth",
    "StageTransition",
    "TelemetrySample",
    "ExperimentTelemetry",
    "TelemetryConfig",
    "build_telemetry_from_envelope",
    "telemetry_available",
    "telemetry_sufficient_for_mechanism",
]
