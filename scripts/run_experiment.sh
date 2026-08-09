#!/bin/bash
# Generic experiment runner for SL_ILT
# Usage: bash run_experiment.sh <variant_name> [epochs]

set -e

VARIANT=${1:-SLILTBaseline}
EPOCHS=${2:-4}

PROJECT_DIR=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
VENV=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv
LOG_DIR=$PROJECT_DIR/logs
mkdir -p $LOG_DIR

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
LOG_FILE=$LOG_DIR/${VARIANT}_${TIMESTAMP}.log

cd $PROJECT_DIR
source $VENV/bin/activate

export CUDA_VISIBLE_DEVICES=2,3

echo "=== SL_ILT Experiment: ${VARIANT} ===" | tee -a $LOG_FILE
echo "Started: $(date)" | tee -a $LOG_FILE
echo "Epochs: $EPOCHS" | tee -a $LOG_FILE
echo "CUDA_VISIBLE_DEVICES=$CUDA_VISIBLE_DEVICES" | tee -a $LOG_FILE
echo "Log: $LOG_FILE" | tee -a $LOG_FILE

# Training
echo "=== Training ===" | tee -a $LOG_FILE
deepspeed lithobench/train.py \
    -m dev/${VARIANT}.py \
    -a ${VARIANT} \
    -i 512 \
    -t ILT \
    -o dev \
    -s MetalSet \
    -n $EPOCHS \
    -b 8 \
    -j 4 \
    -p True \
    2>&1 | tee -a $LOG_FILE

echo "=== Training Complete ===" | tee -a $LOG_FILE

# Evaluation (GPU)
echo "=== Evaluation ===" | tee -a $LOG_FILE
export CUDA_VISIBLE_DEVICES=2
python dev/eval_gpu.py \
    -m dev/${VARIANT}.py \
    -a ${VARIANT} \
    -i 512 \
    -s MetalSet \
    -o dev \
    2>&1 | tee -a $LOG_FILE

echo "=== Experiment Complete: ${VARIANT} ===" | tee -a $LOG_FILE
echo "Finished: $(date)" | tee -a $LOG_FILE
