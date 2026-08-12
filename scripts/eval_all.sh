#!/bin/bash
# Batch evaluation of missing experiment checkpoints
set -e
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
VENV=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin
GPU=0

# Clean caches
rm -rf /tmp/torch_extensions_* 2>/dev/null || true
rm -rf /home/amd/.cache/triton/autotune/* 2>/dev/null || true

eval_exp() {
    local ckpt="$1"   # full path to latest.pt
    local out="$2"    # full path to output metrics.json
    echo "=== Evaluating $ckpt ==="
    CUDA_VISIBLE_DEVICES=$GPU $VENV/python -c "
import sys, json, torch, os, time
sys.path.insert(0, '/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2')
from lithobench.evaluate import evalRaw
from lithobench.dataset import getTargets

ckpt = torch.load('$ckpt', map_location='cuda:$GPU', weights_only=False)
amp_net = ckpt['amp_net']['type'](**ckpt['amp_net']['kwargs'])
pha_net = ckpt['pha_net']['type'](**ckpt['pha_net']['kwargs'])
amp_net.load_state_dict(ckpt['amp_net']['state_dict'])
pha_net.load_state_dict(ckpt['pha_net']['state_dict'])
amp_net.cuda().eval(); pha_net.cuda().eval()

targets = getTargets('MetalSet')
t0 = time.time()
masks = []
for t in targets:
    with torch.no_grad():
        amp = amp_net(t.unsqueeze(0).cuda())
        pha = pha_net(t.unsqueeze(0).cuda())
        mask = (amp.sigmoid() * 0.5 + pha.tanh() * 0.1).squeeze(0).squeeze(0).clamp(0,1)
    masks.append(mask.cpu())

l2s, pvbs, epes = evalRaw(masks, targets)
dt = time.time() - t0

per_testcase = []
for i in range(len(targets)):
    per_testcase.append({'idx': i, 'L2': l2s[i], 'PVB': pvbs[i], 'EPE': epes[i], 'shots': -1})

result = {
    'L2': sum(l2s)/len(l2s),
    'PVB': sum(pvbs)/len(pvbs),
    'EPE': sum(epes)/len(epes),
    'runtime_s': dt,
    'shots': -1.0,
    'benchmark': 'MetalSet',
    'eval_resolution': 2048,
    'per_testcase': per_testcase
}
with open('$out', 'w') as f:
    json.dump(result, f, indent=2)
print(f'DONE: L2={result[\"L2\"]:.1f} PVB={result[\"PVB\"]:.1f} EPE={result[\"EPE\"]:.2f}')
" 2>&1
    echo ""
}

BASE=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2

echo "=== Starting batch eval at $(date) ==="

# P1 - MHSA v1
eval_exp "$BASE/dev_p1_attn/MetalSet_SLILTAttention/checkpoints/stage3/latest.pt" \
         "$BASE/dev_p1_attn/MetalSet_SLILTAttention/metrics.json"

# P2 - ep6, ep8, ep10 on K5
eval_exp "$BASE/dev_p2_ep6/MetalSet_SLILT_K5/checkpoints/stage3/latest.pt" \
         "$BASE/dev_p2_ep6/MetalSet_SLILT_K5/metrics.json"

eval_exp "$BASE/dev_p2_ep8/MetalSet_SLILT_K5/checkpoints/stage3/latest.pt" \
         "$BASE/dev_p2_ep8/MetalSet_SLILT_K5/metrics.json"

eval_exp "$BASE/dev_p2_ep10/MetalSet_SLILT_K5/checkpoints/stage3/latest.pt" \
         "$BASE/dev_p2_ep10/MetalSet_SLILT_K5/metrics.json"

echo "=== ALL DONE at $(date) ==="
df -h / | tail -1
