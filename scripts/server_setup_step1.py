#!/usr/bin/env python3
"""Step 1: Install PyTorch + DeepSpeed on remote server."""
import io
import json
import sys
from pathlib import Path

import paramiko

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# Load config
cfg_path = Path(__file__).resolve().parent.parent / "state" / ".server_config.json"
with open(cfg_path) as f:
    cfg = json.load(f)

print(f"Connecting to {cfg['host']}...")
c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(cfg["host"], username=cfg["user"], password=cfg["password"], timeout=15)

# Upload install script
sftp = c.open_sftp()
sftp.put(str(Path(__file__).resolve().parent / "server_install_deps.sh"), "/tmp/server_install_deps.sh")
sftp.close()
print("Install script uploaded.")

# Run install
print("Running install (this may take several minutes)...")
_, out, err = c.exec_command("bash /tmp/server_install_deps.sh 2>&1", timeout=600)
for line in out.read().decode().split('\n'):
    print(line)
e = err.read().decode()
if e:
    for line in e.split('\n'):
        print("E:", line)
c.close()
print("\nDone.")
