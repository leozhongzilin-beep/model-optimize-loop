# Round 0 Diagnosis — GOAL-ILT-001

**Generated**: 2026-08-07
**Goal**: Reduce EPE of SLILTBaseline on MetalSet (ICCAD-2013 M1)

## Current State

Fresh kickoff. SLILTBaseline is the starting model. No prior experiments in this loop.
Baseline EPE to be measured on first run.

## Symptom Diagnosis

SLILTBaseline holographic neural ILT model uses NN1 (amplitude) → NN2 (phase) → holographic mask
synthesis pipeline. Initial inspection suggests potential improvement areas:

1. **Training recipe**: Fixed number of epochs (4 default) with no per-epoch evaluation — may miss
   best checkpoint before overfitting.
2. **Loss balance**: Single composite loss (L2 + PVB + binary + field + edge) with fixed weights —
   suboptimal annealing schedule may cause different loss terms to compete.
3. **Edge quality**: EPE (edge placement error) is the primary target; edge-aware loss weighting
   could provide finer control than uniform L2.

## Matched Experiences (top-5, from learn --diagnose)

| Rank | Type | Match | Diagnosis Summary |
|------|------|-------|-------------------|
| 1 | TRAINING_STRATEGY_CHANGE | 0.18 | Per-epoch evaluation on fixed test set with CSV logging of L2/PVB/EPE per epoch |
| 2 | LOSS_CHANGE | 0.13 | Two-phase training: pretrain with mask weight decay (w_mask=0.5*0.5^epoch), formal training with w_litho=1-w_mask |
| 3 | TRAINING_STRATEGY_CHANGE | 0.09 | Best-checkpoint saving based on EPE (not final epoch), with PVB tiebreaker |
| 4 | LOSS_CHANGE | 0.07 | Edge ROI weighted loss: extract contours from GT, ±15px band with weight=3, weighted L2 |
| 5 | LOSS_CHANGE | 0.00 | MS-SSIM + L1 composite loss: 0.84*(1-MS-SSIM) + 0.16*L1 for structural + luminance supervision |

## Application to First Experiment

Top matches suggest initial experiment directions:

1. **Per-epoch evaluation** (match #1, #3): Add eval callback during training to track L2/PVB/EPE
   curves per epoch; save best checkpoint by EPE instead of last epoch.
2. **Loss weight scheduling** (match #2): Consider two-phase training with decaying mask weight
   and increasing lithography weight.
3. **Edge-aware loss** (match #4): Apply edge ROI weighting to focus L2 loss on critical edge
   regions where EPE matters most.

These will be incorporated into the first experiment plan's `Candidate.hypothesis_block`.
