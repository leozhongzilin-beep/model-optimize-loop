#!/bin/bash
# Launch SE (SLILT_SE_P1) P1 Architecture experiment
set -e
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
export PATH=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin:$PATH
export CUDA_VISIBLE_DEVICES=2,3

echo "=== P1 Architecture: SE (SLILT_SE_P1) ==="
echo "Started at $(date)"
deepspeed --master_port=30302 lithobench/train.py \
    -m dev/SLILT_SE_P1.py -a SLILT_SE_P1 \
    -i 512 -t ILT -o dev_p1_se -s MetalSet \
    -n 8 -b 8 -j 4 -p True --seed 2026 \
    > /tmp/exp_dev_p1_se.log 2>&1
echo "=== DONE at $(date) ==="
