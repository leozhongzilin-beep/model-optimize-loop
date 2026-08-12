#!/bin/bash
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
export CUDA_VISIBLE_DEVICES=0,1
exec /run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin/deepspeed --master_port=30303 lithobench/train.py -m dev/SLILT_SE_P1.py -a SLILT_SE_P1 -i 512 -t ILT -o dev_p1_se -s MetalSet -n 8 -b 8 -j 4 -p True --seed 2026
