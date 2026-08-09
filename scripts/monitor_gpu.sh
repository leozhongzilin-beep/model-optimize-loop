#!/bin/bash
# Monitor GPU 2 and 3 — wait until both are free
TARGET_GPUS="2,3"
MIN_IDLE_SEC=120  # 2 minutes minimum observation
CHECK_INTERVAL=10

echo "Monitoring GPU $TARGET_GPUS..."
echo "Minimum observation: ${MIN_IDLE_SEC}s"
start_time=$(date +%s)
idle_start=""

while true; do
    now=$(date +%s)
    # Check GPU 2 and 3 utilization
    gpu2_util=$(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits -i 2 2>/dev/null)
    gpu3_util=$(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits -i 3 2>/dev/null)
    gpu2_mem=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits -i 2 2>/dev/null)
    gpu3_mem=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits -i 3 2>/dev/null)

    # Check for running processes on GPU 2 and 3
    gpu2_procs=$(nvidia-smi --query-compute-apps=pid,process_name --format=csv,noheader -i 2 2>/dev/null | wc -l)
    gpu3_procs=$(nvidia-smi --query-compute-apps=pid,process_name --format=csv,noheader -i 3 2>/dev/null | wc -l)

    elapsed=$(($now - $start_time))
    echo "[${elapsed}s] GPU2: util=${gpu2_util}% mem=${gpu2_mem}MiB procs=${gpu2_procs} | GPU3: util=${gpu3_util}% mem=${gpu3_mem}MiB procs=${gpu3_procs}"

    # Consider "free" when utilization < 15% AND memory < 500MiB (just driver overhead)
    gpu2_free=false
    gpu3_free=false
    [ "$gpu2_util" -lt 15 ] && [ "${gpu2_mem:-9999}" -lt 500 ] && [ "${gpu2_procs:-99}" -eq 0 ] && gpu2_free=true
    [ "$gpu3_util" -lt 15 ] && [ "${gpu3_mem:-9999}" -lt 500 ] && [ "${gpu3_procs:-99}" -eq 0 ] && gpu3_free=true

    if $gpu2_free && $gpu3_free; then
        if [ -z "$idle_start" ]; then
            idle_start=$now
            echo "  -> Both GPUs appear free at ${elapsed}s, confirming for ${MIN_IDLE_SEC}s..."
        fi
        idle_duration=$(($now - $idle_start))
        if [ $idle_duration -ge $MIN_IDLE_SEC ]; then
            echo "GPUS_FREE: GPU2 and GPU3 idle for ${idle_duration}s (>= ${MIN_IDLE_SEC}s required)"
            exit 0
        fi
    else
        if [ -n "$idle_start" ]; then
            echo "  -> Activity resumed, resetting idle timer"
            idle_start=""
        fi
    fi

    sleep $CHECK_INTERVAL
done
