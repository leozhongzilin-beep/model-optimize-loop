#!/bin/bash
# GPU evaluation — handles device placement correctly.
# Usage: gpu_eval_patched.sh <gpu_id> <exp_dir> <variant> <variant_file> [img_size]
set -e
export GPU=${1:-0}
export EXP_DIR=$2
export VARIANT=$3
export VARIANT_FILE=$4
export IMG_SIZE=${5:-512}

cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
PYTHON=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin/python
export CUDA_VISIBLE_DEVICES=$GPU

echo "=== $EXP_DIR: $VARIANT (GPU $GPU) at $(date) ==="

$PYTHON << 'PYEOF'
import torch, json, os, sys, time

BASE = "/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2"
sys.path.insert(0, BASE)

EXP_DIR = os.environ["EXP_DIR"]
VARIANT = os.environ["VARIANT"]
VARIANT_FILE = os.environ["VARIANT_FILE"]
IMG_SIZE = int(os.environ["IMG_SIZE"])

from lithobench.dataset import getTargets
from lithobench.model import ModelILT
from lithobench.train import build_config
from ilt.evaluation import epecheck_split
from ilt import bootstrap
import torch.nn.functional as F

class FakeArgs:
    model = VARIANT_FILE
    alias = VARIANT
    img_size = IMG_SIZE
    benchmark = "MetalSet"
    epochs = 1
    batch_size = 4
    njobs = 4
    output = EXP_DIR
    seed = None

cfg, variant, alias, desc = build_config(FakeArgs())

# Bootstrap computes amp_norm from training data if null
bootstrap.ensure_env(auto_install=True)
from ilt.utils import setup_logging
logger = setup_logging()
bootstrap.ensure_all(cfg, logger=logger, rank=0)

# Use variant object (not string) so ModelILT gets correct architecture (e.g. 5x5 kernels)
model = ModelILT(cfg, variant)
# cfg["out_dir"] includes the MetalSet_<variant> subdirectory
loaded = model.load_stages(cfg["out_dir"])
device = model.device
print(f"[eval] weights={loaded} device={device} out_dir={cfg['out_dir']}")

targets, names = getTargets(dataset="MetalSet", cfg=cfg)

# Generate masks
t0 = time.time()
masks = [model.mask_for(t) for t in targets]
print(f"[eval] mask gen: {time.time()-t0:.1f}s")

NATIVE_SIZE = 2048
THRESH = 0.5
sim = model.pipeline.litho

l2s, pvbs, epes = [], [], []
for idx in range(len(targets)):
    mask0 = masks[idx]
    target = targets[idx]
    if not isinstance(mask0, torch.Tensor):
        mask0 = torch.tensor(mask0, dtype=torch.float32)
    if not isinstance(target, torch.Tensor):
        target = torch.tensor(target, dtype=torch.float32)

    # Upsample mask to 2048, binarize
    mask0 = F.interpolate(mask0[None, None, :, :],
                          size=(NATIVE_SIZE, NATIVE_SIZE),
                          mode="nearest")[0, 0]
    mask0 = (mask0 > THRESH).float()

    # Move BOTH to GPU
    mask_gpu = mask0.to(device)
    target_gpu = target.to(device)

    with torch.no_grad():
        printed_nom, printed_max, printed_min = sim(mask_gpu)
        binary_nom = (printed_nom >= THRESH).float()
        binary_max = (printed_max >= THRESH).float()
        binary_min = (printed_min >= THRESH).float()

        l2 = F.mse_loss(binary_nom, target_gpu, reduction="sum").item()
        pvb = torch.sum(binary_max != binary_min).item()

        # epecheck_split has CPU-only tensor ops (line 90-91 of ilt/evaluation.py)
        # Move litho output back to CPU for EPE computation
        inner, outer, _ = epecheck_split(binary_nom.cpu(), target_gpu.cpu())

    l2s.append(l2)
    pvbs.append(pvb)
    epes.append(inner + outer)
    print(f"[Testcase {idx+1}]: L2 {l2:.0f}; PVBand {pvb:.0f}; EPE {inner+outer:.0f}")

mean = lambda xs: sum(xs) / max(1, len(xs))
dt = time.time() - t0
print(f"[Done]: L2 {mean(l2s):.0f}; PVBand {mean(pvbs):.0f}; EPE {mean(epes):.1f}; Runtime: {dt:.2f}s")

# Write metrics — use cfg["out_dir"] which has the correct path
out_dir = cfg["out_dir"]
os.makedirs(out_dir, exist_ok=True)
result = {
    "L2": mean(l2s), "PVB": mean(pvbs), "EPE": mean(epes),
    "runtime_s": dt, "shots": -1.0,
    "variant": VARIANT, "benchmark": "MetalSet",
    "weights": loaded, "train_size": IMG_SIZE,
    "eval_resolution": 2048,
    "per_testcase": [
        {"idx": i+1, "name": names[i] if names else str(i+1),
         "L2": l2s[i], "PVB": pvbs[i], "EPE": epes[i], "shots": -1}
        for i in range(len(targets))
    ]
}
with open(f"{out_dir}/metrics.json", "w") as f:
    json.dump(result, f, indent=2)
print(f"[metrics] written to {out_dir}/metrics.json")
PYEOF

echo "--- Done: $EXP_DIR at $(date) ---"
