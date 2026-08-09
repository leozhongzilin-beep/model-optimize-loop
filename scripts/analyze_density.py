#!/usr/bin/env python3
"""Analyze training data density vs MetalSet testcase density."""
import os, sys, json
sys.path.insert(0, '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2')
from ilt.dataset import SyntheticLayoutDataset, ICCADDataset
import numpy as np

PROJECT = '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2'
DATA_DIR = os.path.join(PROJECT, 'data')

# 1. Training data density
train_dir = os.path.join(DATA_DIR, 'synthetic', 'train')
if os.path.isdir(train_dir):
    ds = SyntheticLayoutDataset(train_dir, 512)
    densities = []
    for i in range(len(ds)):
        layout = ds[i]
        if isinstance(layout, dict):
            img = layout.get('layout', layout.get('image'))
        else:
            img = layout
        if hasattr(img, 'mean'):
            d = img.mean().item()
        else:
            d = float(np.array(img).mean())
        densities.append(d)
    print(f'Training layouts: {len(densities)}')
    print(f'  Density mean: {np.mean(densities):.4f}')
    print(f'  Density std:  {np.std(densities):.4f}')
    print(f'  Density min:  {np.min(densities):.4f}')
    print(f'  Density max:  {np.max(densities):.4f}')
    print(f'  Percentiles: P10={np.percentile(densities,10):.4f} P25={np.percentile(densities,25):.4f} P50={np.percentile(densities,50):.4f} P75={np.percentile(densities,75):.4f} P90={np.percentile(densities,90):.4f}')
else:
    print(f'Train dir not found: {train_dir}')

# 2. MetalSet testcase density
benchmark_dir = os.path.join(PROJECT, 'third_party', 'lithobench', 'benchmark', 'ICCAD2013')
ds2 = ICCADDataset(benchmark_dir, 512)
print(f'\nMetalSet testcases: {len(ds2)}')
for i in range(len(ds2)):
    item = ds2[i]
    target = item.get('native', item.get('target'))
    name = item.get('name', f'TC{i}')
    d = float(target.mean())
    print(f'  {name}: density={d:.4f}')
