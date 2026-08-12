#!/bin/bash
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
export CUDA_VISIBLE_DEVICES=2,3
exec /run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin/deepspeed --master_port=30304 lithobench/train.py -m dev/SLILT_Attn_P1.py -a SLILT_Attn_P1 -i 512 -t ILT -o dev_p1_mhsa -s MetalSet -n 8 -b 8 -j 4 -p True --seed 2026
