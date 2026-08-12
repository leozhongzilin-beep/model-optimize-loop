#!/usr/bin/env python3
"""Batch evaluation of experiment checkpoints on remote server using lithobench/test.py."""
import json, sys, io, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from remote_exec import load_config, get_client

EXPERIMENTS = [
    # (exp_dir, variant, variant_file)
    ("dev_p1_attn", "SLILTAttention", "dev/SLILTAttention.py"),
    ("dev_p2_ep6", "SLILT_K5", "dev/SLILT_K5.py"),
    ("dev_p2_ep8", "SLILT_K5", "dev/SLILT_K5.py"),
    ("dev_p2_ep10", "SLILT_K5", "dev/SLILT_K5.py"),
]

def main():
    cfg = load_config()
    base = cfg["remote_path"]
    venv_bin = f"{base}/../NH_ILT/venv/bin"

    # Write eval script to server
    script_lines = ["#!/bin/bash", "set -e", f"cd {base}"]
    for exp_dir, variant, variant_file in EXPERIMENTS:
        script_lines.append(f"echo '=== {exp_dir}: {variant} ==='")
        script_lines.append(
            f"CUDA_VISIBLE_DEVICES='' {venv_bin}/python lithobench/test.py "
            f"-m {variant_file} -a {variant} -i 512 -t ILT -o {exp_dir} -s MetalSet 2>&1"
        )
        script_lines.append(f"echo '--- Done: {exp_dir} ---'")
    script_lines.append("echo 'ALL DONE'")
    script = "\n".join(script_lines)

    c = get_client(cfg)
    sftp = c.open_sftp()
    sftp.putfo(io.BytesIO(script.encode()), "/tmp/eval_batch.sh")
    sftp.close()

    # Launch in background
    _, out, _ = c.exec_command(
        "chmod +x /tmp/eval_batch.sh && nohup bash /tmp/eval_batch.sh > /tmp/eval_batch_out.log 2>&1 & echo LAUNCHED",
        timeout=10
    )
    print(out.read().decode().strip())
    c.close()
    print("Eval batch launched. Monitor with:")
    print("  python scripts/remote_exec.py cmd 'tail -f /tmp/eval_batch_out.log'")

if __name__ == "__main__":
    main()
