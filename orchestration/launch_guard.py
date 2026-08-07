"""launch_guard — GPU 进程启动前守卫 (2026-08-08 定案)。

每次通过 ``Runner.launch_detached`` 启动新训练前调用：清理上次遗留的训练进程
（restart_spec.json / active_run.json 记录的 pid 若仍存活则 kill_process_tree + 审计），
并报告 GPU 显存占用（占用高且无已知进程可清 → GPU_WARN 警告，不阻断启动）。

不引入常驻进程：守卫是一次性同步执行，启动路径自包含。
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable

from orchestration._common import load_json
from orchestration.watchdog import is_process_alive, kill_process_tree

GPU_MEM_WARN_MB = 6144  # 显存占用警告阈值（RTX 4070 8GB ~75%）

# 候选 pid 来源：重启 spec + 当前活跃 run（二者可能同 pid，合并去重）
PID_SOURCES = ("restart_spec.json", "active_run.json")

GpuSampler = Callable[[], int | None]


def _gpu_memory_used_mb() -> int | None:
    """nvidia-smi 显存占用（MB）。无 GPU 或失败返回 None。"""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
        if out.returncode != 0 or not out.stdout.strip():
            return None
        return int(out.stdout.strip().splitlines()[0])
    except Exception:
        return None


def _candidate_pids(state_dir: Path) -> list[int]:
    """读 restart_spec/active_run 的 pid，合并去重（顺序保序）。"""
    pids: list[int] = []
    for name in PID_SOURCES:
        p = state_dir / name
        if not p.exists():
            continue
        try:
            data = load_json(p) or {}
        except Exception:
            continue
        pid = data.get("pid")
        if isinstance(pid, int) and pid > 0 and pid not in pids:
            pids.append(pid)
    return pids


def pre_launch_guard(
    state_dir: str | Path,
    registry=None,
    alive: Callable[[int | None], bool] = is_process_alive,
    kill: Callable[[int], bool] = kill_process_tree,
    gpu_sampler: GpuSampler | None = None,
) -> dict:
    """启动前守卫：清理上次遗留训练进程 + 报告 GPU 显存占用。返回 report。

    - 候选 pid：``state/restart_spec.json`` + ``state/active_run.json`` 的 pid 字段合并去重。
    - 存活 → kill_process_tree → **alive 复验**（kill 声称成功但进程仍存活也归 fail，防误报 CLEANED）
      → 审计（role="launch_guard"）；kill 失败 → CLEANUP_FAILED + warning。
    - GPU：默认 nvidia-smi memory.used。fail_pids 优先于 GPU_WARN；显存 > GPU_MEM_WARN_MB
      且无已知活进程可清 → GPU_WARN + warning；清理后显存仍高 → CLEANED + 归因 warning
      （提示存在未记录的 GPU 消费者）。
    - ``alive``/``kill``/``gpu_sampler`` 可注入（测试传 fake，不真调 tasklist/nvidia-smi）。
    """
    d = Path(state_dir)
    cleaned: list[int] = []
    warnings: list[str] = []
    fail_pids: list[int] = []

    for pid in _candidate_pids(d):
        if not alive(pid):
            continue
        killed_ok = kill(pid)
        if not killed_ok:
            fail_pids.append(pid)
            warnings.append(f"pid={pid} 存活但 kill 失败")
        elif alive(pid):
            # kill 声称成功但进程仍存活（Windows taskkill 可能返回 0 却没杀掉）→ 复验归 fail
            fail_pids.append(pid)
            warnings.append(f"pid={pid} kill 后仍存活")
        else:
            cleaned.append(pid)

    gpu_mb = gpu_sampler() if gpu_sampler is not None else _gpu_memory_used_mb()
    gpu_high = gpu_mb is not None and gpu_mb > GPU_MEM_WARN_MB
    if fail_pids:
        # fail_pids 优先于 GPU_WARN：有已知进程未能清理 → 更可操作的信号是 CLEANUP_FAILED
        status = "CLEANUP_FAILED"
    elif gpu_high and cleaned:
        # 已清理已知进程但显存仍高 → 存在未记录的 GPU 消费者，warning 记录归因
        warnings.append(
            f"GPU 显存占用 {gpu_mb}MB 仍超 {GPU_MEM_WARN_MB}MB 阈值（已清理 {len(cleaned)} 个已知进程）"
            "——可能还有未记录的 GPU 消费者"
        )
        status = "CLEANED"
    elif gpu_high:
        warnings.append(f"GPU 显存占用 {gpu_mb}MB，超过 {GPU_MEM_WARN_MB}MB 警告阈值且无已知进程可清")
        status = "GPU_WARN"
    elif cleaned:
        status = "CLEANED"
    else:
        status = "CLEAN"

    _audit(registry, cleaned, fail_pids, status)
    return {
        "status": status,
        "cleaned_pids": cleaned,
        "gpu_memory_used_mb": gpu_mb,
        "warnings": warnings,
    }


def _audit(registry, cleaned: list[int], fail_pids: list[int], status: str) -> None:
    if registry is None:
        return
    try:
        registry.append_event({
            "experiment_id": None,
            "role": "launch_guard",
            "tool": "pre_launch_guard",
            "arguments_hash": f"cleaned={cleaned} failed={fail_pids}",
            "result_status": status,
            "duration_ms": 0,
        })
    except Exception:
        pass  # 审计失败不阻断启动


__all__ = ["pre_launch_guard", "GPU_MEM_WARN_MB"]
