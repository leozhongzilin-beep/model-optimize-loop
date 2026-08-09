#!/usr/bin/env python3
"""Analyze contour complexity - pure PyTorch (no cv2 needed)."""
import os, sys
sys.path.insert(0, '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2')
from ilt.dataset import SyntheticLayoutDataset, ICCADDataset
import torch, numpy as np

PROJECT = '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2'
DATA_DIR = os.path.join(PROJECT, 'data')

def edge_pixels(img):
    """Count edge pixels (pixels where binary value differs from neighbor)."""
    if hasattr(img, 'numpy'):
        img = img.numpy()
    img = np.array(img, dtype=np.float32)
    binary = (img > 0.5).astype(np.float32)
    # Horizontal and vertical differences
    h_diff = np.abs(binary[:, 1:] - binary[:, :-1])
    v_diff = np.abs(binary[1:, :] - binary[:-1, :])
    return float(h_diff.sum() + v_diff.sum())

# Training data
train_dir = os.path.join(DATA_DIR, 'synthetic', 'train')
if os.path.isdir(train_dir):
    ds = SyntheticLayoutDataset(train_dir, 512)
    edge_counts = []
    for i in range(min(500, len(ds))):
        layout = ds[i]
        img = layout.get('layout', layout) if isinstance(layout, dict) else layout
        edge_counts.append(edge_pixels(img))
    arr = np.array(edge_counts)
    print(f'Training (n={len(arr)}):')
    print(f'  Edge pixels mean: {arr.mean():.0f}')
    print(f'  Edge pixels std:  {arr.std():.0f}')
    print(f'  P10={np.percentile(arr,10):.0f} P50={np.percentile(arr,50):.0f} P90={np.percentile(arr,90):.0f} P99={np.percentile(arr,99):.0f}')

# MetalSet (2048 native resolution)
benchmark_dir = os.path.join(PROJECT, 'third_party', 'lithobench', 'benchmark', 'ICCAD2013')
ds2 = ICCADDataset(benchmark_dir, 512)
print(f'\nMetalSet:')
for i in range(len(ds2)):
    item = ds2[i]
    target = item.get('native', item.get('target'))
    name = item.get('name', f'TC{i}')
    ep = edge_pixels(target)
    density = float(target.mean())
    print(f'  {name}: edge_px={ep:.0f} density={density:.4f}')
