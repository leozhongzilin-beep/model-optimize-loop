#!/bin/bash
# Launch all 4 P3 Loss experiments on separate GPUs
BASE=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2
VENV=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin

launch() {
    local GPU=$1
    local VARIANT=$2
    local OUT=$3
    local PORT=$4
    echo "Launching $VARIANT on GPU $GPU port $PORT"
    CUDA_VISIBLE_DEVICES=$GPU nohup $VENV/deepspeed --master_port=$PORT \
        $BASE/lithobench/train.py -m dev/${VARIANT}.py -a $VARIANT \
        -i 512 -t ILT -o $OUT -s MetalSet -n 10 -b 8 -j 4 -p True --seed 2026 \
        > /tmp/exp_${VARIANT}.log 2>&1 &
    echo "PID=$!"
}

# Kill any old training
pkill -f "lithobench/train" 2>/dev/null || true
sleep 2

cd $BASE

launch 0 SLILT_K5_HighEdge dev_p3_highedge 30360
launch 1 SLILT_K5_HighPVB dev_p3_highpvb 30361
launch 2 SLILT_K5_EPELoss dev_p3_epeloss 30362
launch 3 SLILT_K5_HighL2 dev_p3_highl2 30363

echo "All launched. Wait for GPU load..."
sleep 10
nvidia-smi --query-gpu=index,memory.used,utilization.gpu --format=csv,noheader
echo "Done."
