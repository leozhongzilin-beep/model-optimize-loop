#!/usr/bin/env python3
"""Monitor GPU 2,3 on remote server until both idle for 2+ minutes."""
import io
import json
import sys
import time
from pathlib import Path

import paramiko

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

cfg_path = Path(__file__).resolve().parent.parent / "state" / ".server_config.json"
with open(cfg_path) as f:
    cfg = json.load(f)

MIN_IDLE = 120
CHECK_INTERVAL = 30

def check_gpus():
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(cfg["host"], username=cfg["user"], password=cfg["password"], timeout=10)
    _, out, _ = c.exec_command(
        "nvidia-smi --query-gpu=index,utilization.gpu,memory.used --format=csv,noheader,nounits -i 2,3",
        timeout=10,
    )
    result = out.read().decode().strip()
    c.close()
    return result

print("=== Initial GPU 2,3 status ===")
print(check_gpus())
print()
print(f"Polling every {CHECK_INTERVAL}s, need {MIN_IDLE}s continuous idle.")

start = time.time()
idle_start = None

while True:
    elapsed = int(time.time() - start)
    raw = check_gpus()
    lines = raw.split("\n")

    gpus_free = True
    for line in lines:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        idx, util, mem = parts[0], int(parts[1]), int(parts[2])
        status = "FREE" if (util < 15 and mem < 500) else f"BUSY(util={util}%, mem={mem}MiB)"
        print(f"[{elapsed:4d}s] GPU {idx}: {status}")
        if util >= 15 or mem >= 500:
            gpus_free = False

    if gpus_free:
        if idle_start is None:
            idle_start = time.time()
            print(f"  -> Both GPUs free, confirming for {MIN_IDLE}s...")
        else:
            idle_dur = int(time.time() - idle_start)
            print(f"  -> Idle for {idle_dur}s / {MIN_IDLE}s")
            if idle_dur >= MIN_IDLE:
                print("GPUS_FREE: confirmed, ready to run.")
                break
    else:
        idle_start = None

    time.sleep(CHECK_INTERVAL)
