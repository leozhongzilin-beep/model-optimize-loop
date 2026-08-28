#!/usr/bin/env python3
"""Upload project tar to server and extract."""
import io
import json
import sys
from pathlib import Path

import paramiko

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# Paths
SCRIPT_DIR = Path(__file__).resolve().parent
TAR_PATH = SCRIPT_DIR.parent.parent.parent / "nhilt_project.tar.gz"
CFG_PATH = SCRIPT_DIR.parent / "state" / ".server_config.json"

with open(CFG_PATH) as f:
    cfg = json.load(f)

REMOTE_TAR = "/tmp/nhilt_project.tar.gz"
REMOTE_BASE = cfg["remote_path"]

print(f"Local tar: {TAR_PATH} ({TAR_PATH.stat().st_size / 1024 / 1024:.1f} MB)")
print(f"Server: {cfg['host']}")

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(cfg["host"], username=cfg["user"], password=cfg["password"], timeout=30)

# Upload tar to /tmp
sftp = c.open_sftp()
print("Uploading to /tmp...")
sftp.put(str(TAR_PATH), REMOTE_TAR)
sftp.close()
print("Upload OK.")

# Create target dir and extract
print(f"Extracting to {REMOTE_BASE}...")
_, out, err = c.exec_command(
    f"mkdir -p {REMOTE_BASE} && cd {REMOTE_BASE} && tar -xzf {REMOTE_TAR} --overwrite 2>&1 && echo EXTRACT_OK",
    timeout=300,
)
output = out.read().decode()
print(output)
e = err.read().decode()
if e:
    print("STDERR:", e[:500])

# Verify
_, out2, _ = c.exec_command(f"ls {REMOTE_BASE}/dev/ && ls {REMOTE_BASE}/lithobench/ && ls {REMOTE_BASE}/third_party/lithobench/benchmark/ICCAD2013/ | head -3", timeout=10)
print("Verify:", out2.read().decode())

c.close()
print("DONE")
