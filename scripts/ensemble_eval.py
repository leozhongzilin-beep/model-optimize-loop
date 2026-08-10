#!/usr/bin/env python3
"""Ensemble evaluation: average masks from multiple trained checkpoints.

Combines masks from different seeds/models via pixel-wise averaging,
then evaluates the ensemble. Reduces variance especially for hard testcases.
"""
import os, sys, time
sys.path.insert(0, '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2')
import torch
from ilt import bootstrap
from ilt.utils import setup_logging
from lithobench.dataset import getTargets
from lithobench.evaluate import evalRaw
from lithobench.model import ModelILT
from lithobench.train import build_config

# Monkeypatch device for eval
import ilt.evaluation as ev_mod
_real_tensor = torch.tensor
def _device_tensor(*a, **kw):
    if 'device' not in kw and a and isinstance(a[0], (list, tuple)):
        kw = {**kw, 'device': torch.device('cuda')}
    return _real_tensor(*a, **kw)
torch.tensor = _device_tensor

class _train_args:
    def __init__(self, model='dev/SLILTBaseline.py', alias='SLILTBaseline',
                 img=512, bench='MetalSet', out='dev'):
        self.model, self.alias, self.img_size = model, alias, img
        self.benchmark, self.output = bench, out
        self.epochs, self.batch_size, self.njobs, self.seed = 1, 4, 4, None

# Models to ensemble (different seeds, same or different configs)
ENSEMBLE_MODELS = [
    ('dev/SLILT_S3LR_vhigh.py', 'SLILT_S3LR_vhigh', 'dev_lr20_s2026_r2'),
    ('dev/SLILT_S3LR_vhigh.py', 'SLILT_S3LR_vhigh', 'dev_lr25_s2025'),
    ('dev/SLILT_S3LR_ultra.py', 'SLILT_S3LR_ultra', 'dev_lr30_s42'),
    ('dev/SLILT_S3LR_vhigh.py', 'SLILT_S3LR_vhigh', 'dev_aug'),
]

bootstrap.ensure_env(auto_install=True)
logger = setup_logging()

# Load base config
cfg, _, _, _ = build_config(_train_args('dev/SLILT_S3LR_vhigh.py', 'SLILT_S3LR_vhigh'))
bootstrap.ensure_all(cfg, logger=logger, rank=0)
device = torch.device('cuda')

# Load each model
models = []
for model_file, alias, out_dir in ENSEMBLE_MODELS:
    args = _train_args(model_file, alias, out=out_dir)
    cfg_m, variant, _, _ = build_config(args)
    bootstrap.ensure_all(cfg_m, logger=logger, rank=0)
    m = ModelILT(cfg_m, variant)
    # cfg_m['out_dir'] has the full path including MetalSet_<alias>
    full_out = cfg_m['out_dir']
    loaded = m.load_stages(full_out) if os.path.isdir(full_out) else m.load(full_out)
    models.append(m)
    cfg = cfg_m
    print(f'Loaded {alias} from {full_out}: {loaded}')

# Evaluate ensemble
targets, names = getTargets(samples=None, dataset='MetalSet', cfg=cfg)
targets_gpu = [t.to(device) for t in targets]
sim = models[0].pipeline.litho

print(f'\nEnsemble of {len(models)} models:')
ens_masks = []
runtimes = []
for idx, t in enumerate(targets_gpu):
    start = time.time()
    masks = []
    for m in models:
        mask = m.mask_for(t)
        masks.append(mask)
    # Average masks then binarize
    avg_mask = torch.stack(masks).mean(dim=0)
    binary = (avg_mask > 0.5).float()
    ens_masks.append(binary)
    runtimes.append((time.time() - start) / len(models))

l2s, pvbs, epes = evalRaw(ens_masks, targets_gpu, litho=sim)
mean = lambda xs: sum(xs)/max(1,len(xs))
print(f'[Initialized]: L2 {mean(l2s):.0f}; PVBand {mean(pvbs):.0f}; EPE {mean(epes):.1f}; Runtime: {mean(runtimes):.2f}s')
for i in range(len(targets)):
    print(f'[Testcase {i+1}]: L2 {l2s[i]:.0f}; PVBand {pvbs[i]:.0f}; EPE {epes[i]:.0f}')
