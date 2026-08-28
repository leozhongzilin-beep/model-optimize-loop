#!/usr/bin/env python3
"""Remote execution helper — reads server config from state/.server_config.json."""
import io
import json
import sys
from pathlib import Path

import paramiko


def load_config():
    cfg_path = Path(__file__).resolve().parent.parent / "state" / ".server_config.json"
    with open(cfg_path) as f:
        return json.load(f)

def get_client(cfg):
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(cfg["host"], username=cfg["user"], password=cfg["password"], timeout=15)
    return c

def run_check(cfg):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    c = get_client(cfg)
    # Upload and run check script
    local_script = Path(__file__).resolve().parent / "server_setup_check.sh"
    sftp = c.open_sftp()
    sftp.put(str(local_script), "/tmp/server_setup_check.sh")
    sftp.close()
    _, out, err = c.exec_command("bash /tmp/server_setup_check.sh", timeout=30)
    print(out.read().decode())
    e = err.read().decode()
    if e:
        print("STDERR:", e)
    c.close()

def run_cmd(cfg, command):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    c = get_client(cfg)
    _, out, err = c.exec_command(command, timeout=60)
    print(out.read().decode())
    e = err.read().decode()
    if e:
        print("STDERR:", e)
    c.close()

def upload_file(cfg, local, remote):
    c = get_client(cfg)
    sftp = c.open_sftp()
    # Ensure remote directory exists (use posixpath to avoid Windows backslash issues)
    remote_dir = remote.rsplit("/", 1)[0] if "/" in remote else "."
    try:
        sftp.stat(remote_dir)
    except FileNotFoundError:
        _, out, _ = c.exec_command(f"mkdir -p {remote_dir}", timeout=10)
        out.read()  # drain
    sftp.put(local, remote)
    sftp.close()
    c.close()
    print(f"Uploaded: {local} -> {remote}")

def upload_dir(cfg, local_dir, remote_dir):
    c = get_client(cfg)
    sftp = c.open_sftp()
    local = Path(local_dir)
    remote_base = remote_dir.rstrip("/")
    # Create remote base
    try:
        sftp.stat(remote_base)
    except FileNotFoundError:
        sftp.mkdir(remote_base)
    # Walk and upload
    for file_path in local.rglob("*"):
        if file_path.is_file():
            rel = file_path.relative_to(local)
            remote_path = f"{remote_base}/{rel}"
            remote_parent = str(Path(remote_path).parent)
            try:
                sftp.stat(remote_parent)
            except FileNotFoundError:
                # Create parent directories recursively
                parts = Path(remote_path).parent.parts
                for i in range(1, len(parts) + 1):
                    try:
                        sftp.stat("/".join(parts[:i]))
                    except FileNotFoundError:
                        sftp.mkdir("/".join(parts[:i]))
            sftp.put(str(file_path), remote_path)
            print(f"  {rel}")
    sftp.close()
    c.close()
    print(f"Uploaded dir: {local_dir} -> {remote_dir}")

def action_install(cfg):
    """Upload and run the dependency install script."""
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    c = get_client(cfg)
    local_script = Path(__file__).resolve().parent / "server_install_deps.sh"
    sftp = c.open_sftp()
    sftp.put(str(local_script), "/tmp/server_install_deps.sh")
    sftp.close()
    print("Install script uploaded. Running (may take 5-10 min)...")
    _, out, err = c.exec_command("bash /tmp/server_install_deps.sh 2>&1", timeout=600)
    print(out.read().decode())
    e = err.read().decode()
    if e:
        print("STDERR:", e)
    c.close()

def action_sync_project(cfg):
    """Sync the local NH_ILT-2.0.1 project to the remote server.
    Uploads: dev/, lithobench/, losses/, pyilt/, configs/, ilt/, main.py, config/
    """
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    project_root = Path(__file__).resolve().parent.parent.parent  # NH_ILT-2.0.1
    remote_base = cfg["remote_path"]

    dirs_to_sync = ["dev", "lithobench", "losses", "pyilt", "ilt", "configs", "config", "third_party"]
    files_to_sync = ["main.py"]

    c = get_client(cfg)
    sftp = c.open_sftp()

    # Create remote base via shell (handles mount points properly)
    c.exec_command(f"mkdir -p {remote_base}", timeout=10)
    print(f"Remote base: {remote_base}")

    # Phase 1: collect all files and create all directories in one batch
    all_files = []
    for dir_name in dirs_to_sync:
        local_dir = project_root / dir_name
        if not local_dir.exists():
            print(f"SKIP (not found): {dir_name}")
            continue
        for file_path in local_dir.rglob("*"):
            if file_path.is_file() and '.git' not in file_path.parts and '__pycache__' not in file_path.parts:
                rel = file_path.relative_to(project_root).as_posix()
                all_files.append((str(file_path), f"{remote_base}/{rel}"))

    # Create parent dirs via shell for-loop (avoids cmd line length limit)
    parent_dirs = sorted(set(str(Path(rf).parent) for _, rf in all_files))
    if parent_dirs:
        # Write dir list to a temp file via SFTP, then read it with shell
        from io import BytesIO
        dir_list = "\n".join(parent_dirs)
        sftp2 = c.open_sftp()
        sftp2.putfo(BytesIO(dir_list.encode()), "/tmp/sync_dirs.txt")
        sftp2.close()
        _, out, err = c.exec_command("while IFS= read -r d; do mkdir -p \"$d\" 2>/dev/null; done < /tmp/sync_dirs.txt && echo DIRS_OK", timeout=120)
        result = out.read().decode() + err.read().decode()
        if "DIRS_OK" not in result:
            print(f"  WARNING: mkdir result: {result[:200]}")

    # Phase 2: upload all files
    total = len(all_files)
    for i, (local_path, remote_path) in enumerate(all_files):
        try:
            sftp.put(local_path, remote_path)
        except Exception as ex:
            print(f"  FAIL: {remote_path} - {ex}")
        if (i + 1) % 50 == 0:
            print(f"  ... {i+1}/{total}")
    print(f"  Uploaded {total} files")

    for fname in files_to_sync:
        local_file = project_root / fname
        if local_file.exists():
            sftp.put(str(local_file), f"{remote_base}/{fname}")
            print(f"Uploaded: {fname}")

    # Also upload optimizer framework
    opt_dir = project_root / "optimizer"
    opt_remote = f"{remote_base}/optimizer"
    print("Uploading optimizer framework...")
    opt_files = []
    for file_path in opt_dir.rglob("*"):
        if file_path.is_file() and '.git' not in file_path.parts and '__pycache__' not in file_path.parts:
            if 'state/.server_config.json' in str(file_path):
                continue
            rel = file_path.relative_to(opt_dir).as_posix()
            opt_files.append((str(file_path), f"{opt_remote}/{rel}"))

    opt_parents = sorted(set(str(Path(rf).parent) for _, rf in opt_files))
    if opt_parents:
        mkdir_cmd = "mkdir -p " + " ".join(opt_parents)
        _, out, err = c.exec_command(mkdir_cmd, timeout=30)
        out.read()
        err.read()

    for local_path, remote_path in opt_files:
        try:
            sftp.put(local_path, remote_path)
        except Exception:
            pass
    print(f"  Done: optimizer ({len(opt_files)} files)")

    sftp.close()
    c.close()
    print(f"\nProject synced to {remote_base}")

def action_run_baseline(cfg):
    """Launch SLILTBaseline training + eval on remote server using DeepSpeed on GPU 2,3 (non-blocking)."""
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    c = get_client(cfg)
    # Upload run script via SFTP
    local_script = Path(__file__).resolve().parent / "run_baseline.sh"
    sftp = c.open_sftp()
    sftp.put(str(local_script), "/tmp/run_baseline.sh")
    sftp.close()
    print("Script uploaded. Launching...")
    # Launch with short timeout — the nohup background process keeps running
    try:
        _, out, _ = c.exec_command(
            'chmod +x /tmp/run_baseline.sh && nohup bash /tmp/run_baseline.sh > /tmp/run_baseline_output.log 2>&1 & echo LAUNCHED',
            timeout=10
        )
        print(out.read().decode().strip())
    except Exception as e:
        # Timeout is expected — the nohup command detaches immediately
        print(f"Launched (expected timeout: {e})")
    c.close()
    print("Baseline training launched.")
    print("Monitor log: remote_exec.py cmd 'tail -20 /tmp/run_baseline_output.log'")

def action_upload_tar(cfg):
    """Upload project tar and extract it on the server."""
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    # Resolve tar path — project root is 2 levels up from optimizer/
    tar_path = (Path(__file__).resolve().parent.parent.parent / "nhilt_project.tar.gz")
    if not tar_path.exists():
        print(f"ERROR: tar not found at {tar_path}")
        return
    remote_tar = "/tmp/nhilt_project.tar.gz"
    remote_base = cfg["remote_path"]

    c = get_client(cfg)
    sftp = c.open_sftp()
    fsize_mb = tar_path.stat().st_size / 1024 / 1024
    print(f"Uploading {fsize_mb:.1f} MB to {remote_tar}...")
    sftp.put(str(tar_path), remote_tar)
    sftp.close()
    print("Upload complete.")

    # Create target dir and extract
    _, out, err = c.exec_command(
        f"mkdir -p {remote_base} && cd {remote_base} && tar -xzf {remote_tar} --overwrite 2>&1 && echo EXTRACT_OK",
        timeout=300,
    )
    print(out.read().decode())
    e = err.read().decode()
    if e:
        print("STDERR:", e[:500])
    # Verify key files
    _, out2, _ = c.exec_command(
        f"ls {remote_base}/dev/ && ls {remote_base}/lithobench/ 2>&1 && ls {remote_base}/third_party/lithobench/benchmark/ICCAD2013/ 2>&1 | head -3",
        timeout=10,
    )
    print("Verify:", out2.read().decode())
    c.close()
    print("Done.")

if __name__ == "__main__":
    cfg = load_config()
    if len(sys.argv) < 2:
        print("Usage: remote_exec.py check|install|sync_project|run_baseline|cmd <command>|upload <local> <remote>")
        sys.exit(1)
    action = sys.argv[1]
    if action == "check":
        run_check(cfg)
    elif action == "install":
        action_install(cfg)
    elif action == "sync_project":
        action_sync_project(cfg)
    elif action == "upload_tar":
        action_upload_tar(cfg)
    elif action == "run_baseline":
        action_run_baseline(cfg)
    elif action == "cmd":
        run_cmd(cfg, sys.argv[2])
    elif action == "upload":
        upload_file(cfg, sys.argv[2], sys.argv[3])
    else:
        print(f"Unknown action: {action}")
        sys.exit(1)
