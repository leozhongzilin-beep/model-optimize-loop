#!/bin/bash
# Baseline training script for SLILTBaseline on MetalSet
set -e

PROJECT_DIR=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
VENV=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv
LOG_DIR=$PROJECT_DIR/logs
mkdir -p $LOG_DIR

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
LOG_FILE=$LOG_DIR/baseline_${TIMESTAMP}.log

cd $PROJECT_DIR
source $VENV/bin/activate

# CRITICAL: Only use CUDA_VISIBLE_DEVICES — do NOT pass --num_gpus/--include to deepspeed
# DeepSpeed ignores CUDA_VISIBLE_DEVICES when those flags are present
export CUDA_VISIBLE_DEVICES=2,3
echo "=== SLILTBaseline Training ===" | tee -a $LOG_FILE
echo "Started: $(date)" | tee -a $LOG_FILE
echo "CUDA_VISIBLE_DEVICES=$CUDA_VISIBLE_DEVICES" | tee -a $LOG_FILE
echo "GPUs visible to PyTorch: $(python -c 'import torch; print(torch.cuda.device_count())')" | tee -a $LOG_FILE
echo "Log: $LOG_FILE" | tee -a $LOG_FILE

# DeepSpeed auto-detects GPUs from CUDA_VISIBLE_DEVICES (no --num_gpus flag!)
deepspeed lithobench/train.py \
    -m dev/SLILTBaseline.py \
    -a SLILTBaseline \
    -i 512 \
    -t ILT \
    -o dev \
    -s MetalSet \
    -n 4 \
    -b 8 \
    -j 4 \
    -p True \
    2>&1 | tee -a $LOG_FILE

echo "=== Training Complete ===" | tee -a $LOG_FILE
echo "Finished: $(date)" | tee -a $LOG_FILE

# Now run evaluation
echo "=== Starting Evaluation ===" | tee -a $LOG_FILE
export CUDA_VISIBLE_DEVICES=2,3
python lithobench/test.py \
    -m dev/SLILTBaseline.py \
    -a SLILTBaseline \
    -i 512 \
    -t ILT \
    -o dev \
    -s MetalSet \
    2>&1 | tee -a $LOG_FILE

echo "=== Evaluation Complete ===" | tee -a $LOG_FILE
echo "Finished: $(date)" | tee -a $LOG_FILE
