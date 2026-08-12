#!/bin/bash
set -e
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
VENV=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin
export CUDA_VISIBLE_DEVICES=2,3
export PATH=$VENV:$PATH

echo "=== K5 ep12 seed2026 started at $(date) ==="
$VENV/deepspeed --master_port=30354 lithobench/train.py \
    -m dev/SLILT_K5.py -a SLILT_K5 \
    -i 512 -t ILT -o dev_p2_ep12 -s MetalSet \
    -n 12 -b 8 -j 4 -p True --seed 2026
echo "=== K5 ep12 seed2026 done at $(date) ==="
