"""One-shot: upload SE+MHSA scripts and launch both experiments.
Run locally: python scripts/deploy_and_launch.py
"""
import io
import json
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "state" / ".server_config.json").read_text())

# Connect
cli = paramiko.SSHClient()
cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
cli.connect(CFG["host"], username=CFG["user"], password=CFG["password"], timeout=15)
sftp = cli.open_sftp()

# Upload SE script
se_script = (ROOT / "scripts" / "run_se.sh").read_text()
sftp.putfo(io.BytesIO(se_script.encode()), "/tmp/run_se.sh")

# Upload MHSA script
mhsa_script = (ROOT / "scripts" / "run_mhsa.sh").read_text()
sftp.putfo(io.BytesIO(mhsa_script.encode()), "/tmp/run_mhsa.sh")
sftp.close()

# Launch both
_, out, err = cli.exec_command(
    "bash /tmp/run_se.sh > /tmp/exp_dev_p1_se.log 2>&1 & "
    "bash /tmp/run_mhsa.sh > /tmp/exp_dev_p1_mhsa.log 2>&1 & "
    "echo LAUNCHED_BOTH",
    timeout=15
)
print(out.read().decode().strip())
e = err.read().decode()
if e:
    print("ERR:", e[:200])
cli.close()
print("Done — SE on GPU 0,1 | MHSA on GPU 2,3")
