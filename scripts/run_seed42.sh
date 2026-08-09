#!/bin/bash
export PATH=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin:$PATH
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
export CUDA_VISIBLE_DEVICES=2,3
deepspeed lithobench/train.py -m dev/SLILTBaseline.py -a SLILTBaseline -i 512 -t ILT -o dev -s MetalSet -n 4 -b 8 -j 4 -p True --seed 42
echo TRAIN_DONE
export CUDA_VISIBLE_DEVICES=2
python dev/eval_gpu.py -m dev/SLILTBaseline.py -a SLILTBaseline -i 512 -s MetalSet -o dev
echo EVAL_DONE
