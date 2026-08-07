"""M8: runner — 受控执行后端 (PRD §4.3 M8, Spec §12/§17.3)。

- local: subprocess，Windows 原生（RTX 4070 8GB）跑 smoke / 短实验。
- ssh: `ssh user@host "cd remote && ..."` 流式回传，scp 拉回结果。
- 每次调用记录审计日志（registry.append_event）。

异常分类（Spec §12.3）：CUDA_OOM / NAN_LOSS / GRADIENT_EXPLOSION / TIMEOUT / PROCESS_CRASH /
DATA_LOADING_ERROR / METRIC_PARSE_FAILURE / UNKNOWN_FAILURE。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable

from orchestration.schema import RunResult, RunSpec

MetricsParser = Callable[[str], dict | None]

_OOM_PATTERNS = ["out of memory", "cuda out of memory", "CUDA_OOM", "RuntimeError: CUDA"]
_NAN_PATTERNS = ["nan", "nan loss", "loss is nan", "gradient is nan"]
_GRAD_PATTERNS = ["gradient explosion", "grad_norm: inf", "clip_grad_norm"]
_DATA_PATTERNS = ["dataloader worker", "data loading error", "FileNotFoundError"]


def classify_exit(exit_code: int, timed_out: bool, log_text: str) -> tuple[str, str | None]:
    """返回 (status, error_category)。status ∈ COMPLETED/CRASHED/TIMEOUT/OOM/NAN/INVALID。"""
    text = log_text.lower()
    if timed_out:
        return "TIMEOUT", "TIMEOUT"
    if any(p in text for p in _OOM_PATTERNS):
        return "OOM", "CUDA_OOM"
    if any(p in text for p in _NAN_PATTERNS):
        return "NAN", "NAN_LOSS"
    if any(p in text for p in _GRAD_PATTERNS):
        return "NAN", "GRADIENT_EXPLOSION"
    if any(p in text for p in _DATA_PATTERNS):
        return "CRASHED", "DATA_LOADING_ERROR"
    if exit_code != 0:
        return "CRASHED", "PROCESS_CRASH"
    return "COMPLETED", None


class Runner:
    def __init__(
        self,
        parse_metrics: MetricsParser | None = None,
        registry=None,
        python_exe: str | None = None,
    ):
        """parse_metrics: stdout 文本 → 指标 dict | None。None 表示解析失败（结果 INVALID）。"""
        self.parse_metrics = parse_metrics
        self.registry = registry
        self.python = python_exe or (shutil.which("python") or "python")

    # ------------------------------------------------------------------ #
    # 命令构造
    # ------------------------------------------------------------------ #

    def build_command(self, spec: RunSpec) -> list[str]:
        args = list(spec.command_args)
        if spec.config:
            args += ["--config", spec.config]
        if spec.backend == "local":
            entry = str(Path(spec.workspace) / spec.entrypoint)
            return [self.python, entry, *args]
        # ssh
        if not spec.ssh_host:
            raise ValueError("ssh backend 需要 ssh_host")
        user = f"{spec.ssh_user}@" if spec.ssh_user else ""
        remote = f"cd {spec.remote_path or spec.workspace} && {self.python} {spec.entrypoint} " + " ".join(args)
        return ["ssh", f"{user}{spec.ssh_host}", remote]

    # ------------------------------------------------------------------ #
    # 资源采样
    # ------------------------------------------------------------------ #

    def sample_resources(self, host: str | None = None) -> dict:
        """nvidia-smi 采样（GPU 显存/利用率）。无 GPU 或失败返回 {}。"""
        base = ["ssh", host] if host else []
        try:
            out = subprocess.run(
                base + [
                    "nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if out.returncode != 0 or not out.stdout.strip():
                return {}
            first = out.stdout.strip().splitlines()[0].split(", ")
            return {"gpu_memory_used_mb": int(first[0]), "gpu_memory_total_mb": int(first[1]),
                    "gpu_util_percent": int(first[2])}
        except Exception:
            return {}

    # ------------------------------------------------------------------ #
    # 主运行
    # ------------------------------------------------------------------ #

    def run(
        self,
        spec: RunSpec,
        stdout_path: str | None = None,
        stderr_path: str | None = None,
    ) -> RunResult:
        start = time.time()
        cmd = self.build_command(spec)
        out_path = Path(stdout_path or spec.stdout_path or f"logs/{spec.experiment_id}.stdout.log")
        err_path = Path(stderr_path or spec.stderr_path or f"logs/{spec.experiment_id}.stderr.log")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        err_path.parent.mkdir(parents=True, exist_ok=True)

        env = dict(os.environ)
        env.update(spec.env or {})
        timeout_s = spec.resource_limits.get("timeout_seconds", 3600)

        timed_out = False
        with out_path.open("w", encoding="utf-8", errors="replace") as out, \
                err_path.open("w", encoding="utf-8", errors="replace") as err:
            try:
                proc = subprocess.Popen(cmd, cwd=spec.workspace, stdout=out, stderr=err, env=env)
                proc.wait(timeout=timeout_s)
                exit_code = proc.returncode
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except Exception:
                    pass
                timed_out = True
                exit_code = -9

        duration_s = time.time() - start
        log_text = ""
        if out_path.exists():
            log_text = out_path.read_text(encoding="utf-8", errors="replace")

        status, category = classify_exit(exit_code, timed_out, log_text)
        metrics: dict | None = None
        if self.parse_metrics is not None:
            try:
                metrics = self.parse_metrics(log_text)
            except Exception:
                metrics = None
            if status == "COMPLETED" and metrics is None:
                status = "INVALID"
                category = "METRIC_PARSE_FAILURE"

        result = RunResult(
            experiment_id=spec.experiment_id,
            exit_code=exit_code,
            status=status,
            error_category=category,
            stdout_path=str(out_path),
            stderr_path=str(err_path),
            duration_s=round(duration_s, 3),
            metrics=metrics,
            resource_usage=self.sample_resources(),
        )
        self.audit(
            experiment_id=spec.experiment_id, role="runner", tool=f"run.{spec.backend}",
            arguments_hash=result.experiment_id, result_status=status,
            duration_ms=int(duration_s * 1000),
        )
        return result

    def launch_detached(
        self,
        spec: RunSpec,
        state_dir: str | None = None,
        changed_files: list[str] | None = None,
        guard: bool = True,
    ) -> int:
        """非阻塞启动训练并持久化重启 spec（供 watchdog 监控/重启）。

        - 与阻塞的 ``run()`` 不同：立即返回 pid，进程在后台运行。
        - 若给定 ``state_dir``（框架 state/ 目录），会调用 watchdog.record_launch
          写入 restart_spec.json + active_run.json pid；``changed_files`` 一并持久化，
          供 watchdog 在 RESTART_EXHAUSTED 时自动回滚实验改动（MVP 3）。
        - 启动前守卫（2026-08-08）：Popen 之前先跑 launch_guard.pre_launch_guard，
          清理 restart_spec/active_run 记录的上一轮遗留进程 + 报告 GPU 显存占用
          （audit 由守卫记录），再启动新训练，避免 GPU 进程越积越多。``guard=False``
          可禁用（测试/显式裸启动）。
        - 日志追加写入 spec.stdout_path / spec.stderr_path（默认 logs/<exp>.stdout.log）。
        """
        if state_dir and guard:
            # 延迟导入避免 circular import（launch_guard 依赖 watchdog，watchdog 依赖 runner）
            from orchestration.launch_guard import pre_launch_guard

            pre_launch_guard(state_dir, registry=self.registry)
        cmd = self.build_command(spec)
        # 日志路径相对 spec.workspace 解析（与 watchdog 一致），非父进程 cwd
        ws = Path(spec.workspace)
        out_path = ws / (spec.stdout_path or f"logs/{spec.experiment_id}.stdout.log")
        err_path = ws / (spec.stderr_path or f"logs/{spec.experiment_id}.stderr.log")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        err_path.parent.mkdir(parents=True, exist_ok=True)

        env = dict(os.environ)
        env.update(spec.env or {})

        proc = subprocess.Popen(
            cmd,
            cwd=spec.workspace,
            stdout=out_path.open("a", encoding="utf-8", errors="replace"),
            stderr=err_path.open("a", encoding="utf-8", errors="replace"),
            env=env,
        )
        if state_dir:
            # 延迟导入避免 circular import（watchdog 依赖 runner）
            from orchestration.watchdog import record_launch

            record_launch(spec, proc.pid, state_dir, changed_files)
        return proc.pid

    # ------------------------------------------------------------------ #
    # ssh 结果拉回
    # ------------------------------------------------------------------ #

    def fetch_results(self, spec: RunSpec, remote_run_dir: str) -> Path:
        """scp 拉回远端 metrics/日志到本地 logs/ 目录。返回本地目录。"""
        if spec.backend != "ssh" or not spec.ssh_host:
            raise ValueError("fetch_results 仅适用于 ssh backend")
        user = f"{spec.ssh_user}@" if spec.ssh_user else ""
        local = Path("logs") / spec.experiment_id / "remote"
        local.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["scp", "-r", f"{user}{spec.ssh_host}:{remote_run_dir}/.", str(local)],
            check=False,
        )
        return local

    # ------------------------------------------------------------------ #
    # 审计
    # ------------------------------------------------------------------ #

    def audit(self, *, experiment_id: str, role: str, tool: str,
              arguments_hash: str, result_status: str, duration_ms: int) -> None:
        if self.registry is None:
            return
        self.registry.append_event(
            {
                "experiment_id": experiment_id, "role": role, "tool": tool,
                "arguments_hash": arguments_hash, "result_status": result_status,
                "duration_ms": duration_ms,
            }
        )
