#!/bin/bash
# Evaluate checkpoints using lithobench/test.py (official evaluation pipeline)
set -e
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
VENV=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin
GPU=0

# Clean caches
rm -rf /tmp/torch_extensions_* 2>/dev/null || true
rm -rf /home/amd/.cache/triton/autotune/* 2>/dev/null || true

eval_exp() {
    local variant_file="$1"   # e.g. dev/SLILT_K5.py
    local variant_alias="$2"  # e.g. SLILT_K5
    local out_dir="$3"        # e.g. dev_p2_ep8
    local img_size="${4:-512}"

    echo "=== Evaluating $variant_alias from $out_dir ==="
    CUDA_VISIBLE_DEVICES=$GPU $VENV/python lithobench/test.py \
        -m "$variant_file" -a "$variant_alias" \
        -i "$img_size" -t ILT -o "$out_dir" -s MetalSet 2>&1
    echo "--- Done: $variant_alias ---"
}

echo "=== Starting batch eval at $(date) ==="
echo ""

# dev_p1_attn: variant=SLILTAttention (old MHSA, may have wrong LR)
eval_exp "dev/SLILTAttention.py" "SLILTAttention" "dev_p1_attn" 512

# dev_p2_ep6: variant=SLILT_K5, epochs=6
eval_exp "dev/SLILT_K5.py" "SLILT_K5" "dev_p2_ep6" 512

# dev_p2_ep8: variant=SLILT_K5, epochs=8
eval_exp "dev/SLILT_K5.py" "SLILT_K5" "dev_p2_ep8" 512

# dev_p2_ep10: variant=SLILT_K5, epochs=10
eval_exp "dev/SLILT_K5.py" "SLILT_K5" "dev_p2_ep10" 512

echo ""
echo "=== ALL DONE at $(date) ==="
df -h / | tail -1
