#!/usr/bin/env python3
"""Deep analysis: TC#2 root cause investigation."""
import os, sys, json
sys.path.insert(0, '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2')
from ilt.dataset import ICCADDataset, SyntheticLayoutDataset
import torch, numpy as np

PROJECT = '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2'

# 1. TC#2 spatial pattern analysis
benchmark_dir = os.path.join(PROJECT, 'third_party', 'lithobench', 'benchmark', 'ICCAD2013')
ds = ICCADDataset(benchmark_dir, 512)
print('='*60)
print('1. PER-TESTCASE SPATIAL ANALYSIS')
print('='*60)
for i in range(len(ds)):
    item = ds[i]
    target = item.get('native', item.get('target'))
    name = item.get('name', f'TC{i}')
    t = target.float()
    density = t.mean().item()
    # Edge complexity (gradient magnitude)
    dx = (t[:, 1:] - t[:, :-1]).abs().sum()
    dy = (t[1:, :] - t[:-1, :]).abs().sum()
    edge = (dx + dy).item()
    # Spatial clustering: variance of local density in 64x64 blocks
    bs = 64
    H, W = t.shape
    blocks = []
    for r in range(0, H, bs):
        for c in range(0, W, bs):
            block = t[r:r+bs, c:c+bs]
            blocks.append(block.mean().item())
    local_var = np.var(blocks)
    # Number of connected components (holes/fragments)
    binary = (t > 0.5).numpy().astype(np.uint8)
    # Simplified: count transitions in horizontal scan
    h_transitions = (binary[:, 1:] != binary[:, :-1]).sum()
    v_transitions = (binary[1:, :] != binary[:-1, :]).sum()
    complexity = (h_transitions + v_transitions).item()

    print(f'{name}: density={density:.4f} edge={edge:.0f} local_var={local_var:.6f} complexity={complexity}')

# 2. Training data vs TC#2 distribution comparison
print()
print('='*60)
print('2. TRAINING DATA vs TC#2 COMPARISON')
print('='*60)
train_dir = os.path.join(PROJECT, 'data', 'synthetic', 'train')
train_ds = SyntheticLayoutDataset(train_dir, 512)

# Compute statistics for TC#2 and training data
tc2_item = ds[2]
tc2_t = tc2_item['native'].float()

# Key metric: edge-to-density ratio
tc2_density = tc2_t.mean().item()
tc2_edge = (torch.abs(tc2_t[:, 1:] - tc2_t[:, :-1]).sum() +
            torch.abs(tc2_t[1:, :] - tc2_t[:-1, :]).sum()).item()
tc2_ratio = tc2_edge / (tc2_density + 1e-8)

# Compute same for training samples
ratios = []
densities = []
for i in range(min(500, len(train_ds))):
    layout = train_ds[i]
    img = layout.get('layout', layout) if isinstance(layout, dict) else layout
    t = img.float()
    d = t.mean().item()
    e = (torch.abs(t[:, 1:] - t[:, :-1]).sum() + torch.abs(t[1:, :] - t[:-1, :]).sum()).item()
    ratios.append(e / (d + 1e-8))
    densities.append(d)

print(f'TC#2 density={tc2_density:.4f} edge/density ratio={tc2_ratio:.0f}')
print(f'Training density: mean={np.mean(densities):.4f} std={np.std(densities):.4f}')
print(f'Training edge/density: mean={np.mean(ratios):.0f} std={np.std(ratios):.0f}')
print(f'TC#2 ratio vs training mean: {tc2_ratio/np.mean(ratios):.2f}x')

# Percentile of TC#2 density and ratio in training distribution
density_pct = (np.array(densities) < tc2_density).mean() * 100
ratio_pct = (np.array(ratios) < tc2_ratio).mean() * 100
print(f'TC#2 density percentile: {density_pct:.0f}%')
print(f'TC#2 edge/density percentile: {ratio_pct:.0f}%')

# 3. Per-testcase EPE vs spatial features correlation
print()
print('='*60)
print('3. EPE vs SPATIAL FEATURES (using known best results)')
print('='*60)
# Best overall EPE per testcase from EXP-034-like config
best_epes = [6, 0, 36, 1, 4, 1, 0, 0, 1, 0]  # from EXP-034/032
testcases = ['M1_test1','M1_test2','M1_test3','M1_test4','M1_test5',
             'M1_test6','M1_test7','M1_test8','M1_test9','M1_test10']

for i in range(10):
    item = ds[i]
    name = testcases[i]
    t = item['native'].float()
    d = t.mean().item()
    e = (torch.abs(t[:, 1:] - t[:, :-1]).sum() + torch.abs(t[1:, :] - t[:-1, :]).sum()).item()
    ratio = e / (d + 1e-8)
    epe = best_epes[i]
    bar = '█' * min(40, epe)
    print(f'{name}: EPE={epe:3d} {bar} density={d:.4f} edge/density_ratio={ratio:.0f}')
