#!/bin/bash
# Launch MHSA (SLILT_Attn_P1 4-head) P1 Architecture experiment
set -e
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
export PATH=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin:$PATH
export CUDA_VISIBLE_DEVICES=0,1

echo "=== P1 Architecture: MHSA (SLILT_Attn_P1) ==="
echo "Started at $(date)"
deepspeed --master_port=30301 lithobench/train.py \
    -m dev/SLILT_Attn_P1.py -a SLILT_Attn_P1 \
    -i 512 -t ILT -o dev_p1_mhsa -s MetalSet \
    -n 8 -b 8 -j 4 -p True --seed 2026 \
    > /tmp/exp_dev_p1_mhsa.log 2>&1
echo "=== DONE at $(date) ==="
