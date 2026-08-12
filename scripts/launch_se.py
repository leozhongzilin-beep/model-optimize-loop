"""Launch SE experiment on remote server via paramiko."""
import json, sys, io
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Use remote_exec's connection logic
from scripts.remote_exec import load_config, get_client

cfg = load_config()
c = get_client(cfg)

launch_cmd = (
    "cd /run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2 && "
    "CUDA_VISIBLE_DEVICES=0,1 "
    "PATH=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin:$PATH "
    "nohup deepspeed --master_port=30303 lithobench/train.py "
    "-m dev/SLILT_SE_P1.py -a SLILT_SE_P1 "
    "-i 512 -t ILT -o dev_p1_se -s MetalSet "
    "-n 8 -b 8 -j 4 -p True --seed 2026 "
    "> /tmp/exp_dev_p1_se.log 2>&1 & echo LAUNCHED"
)

stdin, stdout, stderr = c.exec_command(launch_cmd, timeout=15)
out = stdout.read().decode()
err = stderr.read().decode()
print(f"SE launch: {out}")
if err:
    print(f"STDERR: {err}")
c.close()
