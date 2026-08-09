#!/bin/bash
# Stage3-only fine-tune from baseline checkpoint
export PATH=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin:$PATH
cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
export CUDA_VISIBLE_DEVICES=2,3

BASELINE_DIR=dev/MetalSet_SLILTBaseline

echo "=== Stage3 Fine-tune: SLILTFineTune ==="
echo "Loading checkpoint from: $BASELINE_DIR"

# Stage3-only training from baseline checkpoint
deepspeed lithobench/train.py \
    -m dev/SLILTFineTune.py \
    -a SLILTFineTune \
    -i 512 -t ILT -o dev -s MetalSet \
    -n 4 -b 8 -j 4 \
    --stages 3 \
    --load $BASELINE_DIR \
    -p False
echo TRAIN_DONE

# Evaluation
export CUDA_VISIBLE_DEVICES=2
python dev/eval_gpu.py \
    -m dev/SLILTFineTune.py \
    -a SLILTFineTune \
    -i 512 -s MetalSet -o dev
echo EVAL_DONE
