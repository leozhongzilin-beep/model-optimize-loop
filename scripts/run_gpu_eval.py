#!/usr/bin/env python3
"""GPU-based batch evaluation. Fixes device placement for proper litho simulation.

Usage: python scripts/run_gpu_eval.py
"""
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from remote_exec import get_client, load_config

# Experiments to evaluate: (exp_dir, variant, variant_file, gpu_id)
EXPERIMENTS = [
    ("dev_p2_ep6", "SLILT_K5", "dev/SLILT_K5.py", 0),
    ("dev_p2_ep8", "SLILT_K5", "dev/SLILT_K5.py", 1),
    ("dev_p2_ep10", "SLILT_K5", "dev/SLILT_K5.py", 2),
]

EVAL_SCRIPT = """#!/bin/bash
set -e
cd {base}
export CUDA_VISIBLE_DEVICES={gpu}
echo "=== {exp_dir}: {variant} (GPU {gpu}) ==="
{python} -c "
import torch, json, os, sys, time
sys.path.insert(0, '{base}')
from lithobench.dataset import getTargets
from lithobench.model import ModelILT
from lithobench.train import build_config
from lithobench.evaluate import evalRaw

class FakeArgs:
    model = '{variant_file}'
    alias = '{variant}'
    img_size = {img_size}
    benchmark = 'MetalSet'
    epochs = 1
    batch_size = 4
    njobs = 4
    output = '{exp_dir}'
    seed = None

cfg, _, _, _ = build_config(FakeArgs())
model = ModelILT(cfg, '{variant}')
model.load_stages('{base}/{exp_dir}')

print(f'[eval] model on {{next(model.pipeline.parameters()).device}}')

targets, names = getTargets(dataset='MetalSet', cfg=cfg)

# Move targets to GPU so litho sim matches
device = next(model.pipeline.parameters()).device
targets = [t.to(device) for t in targets]

masks = []
t0 = time.time()
for t in targets:
    mask = model.mask_for(t.cpu())  # mask_for handles its own device
    masks.append(mask)
dt = time.time() - t0

# litho sim on GPU — needs targets on same device
sim = model.pipeline.litho
l2s, pvbs, epes = evalRaw(masks, [t.cpu() for t in targets], litho=sim)

result = {{
    'L2': sum(l2s)/len(l2s),
    'PVB': sum(pvbs)/len(pvbs),
    'EPE': sum(epes)/len(epes),
    'runtime_s': dt,
    'shots': -1.0,
    'variant': '{variant}',
    'benchmark': 'MetalSet',
    'weights': 'stage3',
    'train_size': {img_size},
    'eval_resolution': 2048,
    'per_testcase': [
        {{'idx': i+1, 'name': names[i] if names else str(i+1),
          'L2': l2s[i], 'PVB': pvbs[i], 'EPE': epes[i], 'shots': -1}}
        for i in range(len(targets))
    ]
}}

out_dir = '{base}/{exp_dir}/MetalSet_{variant}'
os.makedirs(out_dir, exist_ok=True)
with open(f'{{out_dir}}/metrics.json', 'w') as f:
    json.dump(result, f, indent=2)
print(f'[eval] DONE: L2={{result[\"L2\"]:.1f}} PVB={{result[\"PVB\"]:.1f}} EPE={{result[\"EPE\"]:.2f}}')
" 2>&1
echo "--- Done: {exp_dir} ---"
"""


def main():
    cfg = load_config()
    base = cfg["remote_path"]
    venv_python = f"{base}/../NH_ILT/venv/bin/python"

    # Fix device issue: evalRaw needs targets on same device as litho sim.
    # The litho sim is on GPU, but targets are CPU. mask_for returns CPU masks.
    # Solution: run litho sim with CPU tensors OR move targets.
    #
    # Actually the cleanest fix: keep the litho sim on GPU, but ensure
    # targets passed to evalRaw are on the same GPU. evalRaw already
    # handles mask binarization on its own.
    #
    # But the real bug is in test.run(mask, target) inside evaluation.py
    # where F.mse_loss(binary_nom, target) fails because binary_nom is GPU
    # (from _sim on GPU) but target is CPU.
    #
    # WORKAROUND: ensure targets are on GPU before calling evalRaw.

    c = get_client(cfg)

    # Kill any existing eval
    c.exec_command('pkill -f "test.py" 2>/dev/null; echo ok', timeout=5)

    # Build and launch each eval in parallel (different GPUs)
    for exp_dir, variant, variant_file, gpu in EXPERIMENTS:
        # Find actual MetalSet directory
        _, out, _ = c.exec_command(
            f'ls -d {base}/{exp_dir}/MetalSet_*/ 2>/dev/null | head -1', timeout=5)
        metal_dir = out.read().decode().strip()
        if not metal_dir:
            print(f'SKIP {exp_dir}: no MetalSet dir')
            continue

        # Get train_size from meta
        _, out2, _ = c.exec_command(f'cat {metal_dir}/train_meta.json 2>/dev/null', timeout=5)
        try:
            meta = json.loads(out2.read().decode())
            img_size = meta.get('train_size', 512)
        except (json.JSONDecodeError, AttributeError, TypeError):
            img_size = 512

        script = EVAL_SCRIPT.format(
            base=base, gpu=gpu, exp_dir=exp_dir, variant=variant,
            variant_file=variant_file, img_size=img_size, python=venv_python
        )

        sftp = c.open_sftp()
        sftp.putfo(io.BytesIO(script.encode()), f'/tmp/eval_gpu_{exp_dir}.sh')
        sftp.close()

        # Launch non-blocking
        _, out3, _ = c.exec_command(
            f'chmod +x /tmp/eval_gpu_{exp_dir}.sh && '
            f'nohup bash /tmp/eval_gpu_{exp_dir}.sh > /tmp/eval_{exp_dir}.log 2>&1 & '
            f'echo LAUNCHED_PID=$!',
            timeout=5
        )
        print(f'{exp_dir}: {out3.read().decode().strip()}')

    c.close()
    print('\nAll launched. Monitor:')
    for exp_dir, _, _, _ in EXPERIMENTS:
        print(f'  tail -5 /tmp/eval_{exp_dir}.log')


if __name__ == "__main__":
    main()
