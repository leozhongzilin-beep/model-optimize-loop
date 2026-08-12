#!/bin/bash
# Evaluate ATTN2 (SLILT_Attn_P1) — P1 MHSA 4-head architecture experiment
# Run on GPU 0 after K5 ep8 finishes
set -e
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
export PATH=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin:$PATH
export CUDA_VISIBLE_DEVICES=0

echo "=== EVAL ATTN2 (SLILT_Attn_P1 MHSA 4-head) ==="
echo "Started at $(date)"
python lithobench/test.py -m dev/SLILT_Attn_P1.py -a SLILT_Attn_P1 -i 512 -t ILT -o dev_p1_attn2 -s MetalSet
echo "=== DONE at $(date) ==="
