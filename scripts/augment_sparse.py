#!/usr/bin/env python3
"""Augment training data: oversample sparse layouts with high edge/density ratio.

Copies the sparsest 25% layouts (2x) and the top 10% (4x) to shift the
training distribution toward TC#2's regime (edge/density=152k vs mean=31k).
"""
import os, sys, shutil, random
sys.path.insert(0, '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2')
from ilt.dataset import SyntheticLayoutDataset
import torch, numpy as np

PROJECT = '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2'
DATA = os.path.join(PROJECT, 'data', 'synthetic', 'train')

# 1. Analyze current training data
ds = SyntheticLayoutDataset(DATA, 512)
ratios = []
for i in range(len(ds)):
    layout = ds[i]
    img = layout.get('layout', layout) if isinstance(layout, dict) else layout
    t = img.float()
    d = t.mean().item()
    e = (torch.abs(t[:, 1:] - t[:, :-1]).sum() + torch.abs(t[1:, :] - t[:-1, :]).sum()).item()
    ratios.append((i, e / (d + 1e-8)))

ratios.sort(key=lambda x: x[1], reverse=True)
N = len(ratios)
print(f'Total training layouts: {N}')
print(f'Edge/density ratio: mean={np.mean([r[1] for r in ratios]):.0f} P50={np.percentile([r[1] for r in ratios],50):.0f} P90={np.percentile([r[1] for r in ratios],90):.0f} max={ratios[0][1]:.0f}')
print(f'TC#2 ratio: 152007')
print()

# 2. Find existing files to copy
files = sorted([f for f in os.listdir(DATA) if f.endswith('.png')])
print(f'Layout files: {len(files)}')

# 3. Oversample top sparsest
# Top 10% → copy 4x
top10_n = max(1, N // 10)
top10_indices = [ratios[i][0] for i in range(top10_n)]
top10_files = [files[i] for i in top10_indices if i < len(files)]
print(f'Top 10% layouts (ratio > {ratios[top10_n-1][1]:.0f}): {len(top10_files)}')

# Top 25% → copy 2x
top25_n = max(1, N // 4)
top25_indices = [ratios[i][0] for i in range(top10_n, top25_n)]
top25_files = [files[i] for i in top25_indices if i < len(files)]
print(f'Top 25% layouts (ratio > {ratios[top25_n-1][1]:.0f}): {len(top25_files)}')

# 4. Create augmented copies
copied = 0
for i, fname in enumerate(top10_files):
    src = os.path.join(DATA, fname)
    for c in range(3):  # copy 3x (original + 3 = 4x)
        dst = os.path.join(DATA, f'aug10_{c}_{fname}')
        if not os.path.exists(dst):
            shutil.copy2(src, dst)
            copied += 1

for i, fname in enumerate(top25_files):
    src = os.path.join(DATA, fname)
    if not os.path.exists(os.path.join(DATA, f'aug25_{fname}')):
        shutil.copy2(src, os.path.join(DATA, f'aug25_{fname}'))
        copied += 1

print(f'Copied {copied} augmented layouts')
print(f'New total: ~{N + copied} layouts')

# 5. Verify new distribution
ds2 = SyntheticLayoutDataset(DATA, 512)
ratios2 = []
for i in range(min(1000, len(ds2))):
    layout = ds2[i]
    img = layout.get('layout', layout) if isinstance(layout, dict) else layout
    t = img.float()
    d = t.mean().item()
    e = (torch.abs(t[:, 1:] - t[:, :-1]).sum() + torch.abs(t[1:, :] - t[:-1, :]).sum()).item()
    ratios2.append(e / (d + 1e-8))

print(f'\nAfter augmentation:')
print(f'Edge/density ratio: mean={np.mean(ratios2):.0f} P90={np.percentile(ratios2,90):.0f} max={np.max(ratios2):.0f}')
print(f'TC#2 ratio: 152007')
