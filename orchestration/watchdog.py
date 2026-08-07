"""M13: watchdog — 独立心跳守护 (PRD 扩展, 30min 调度触发, 低预算, 无 LLM)。

调度器（Windows 任务计划 / cron）每 30 分钟触发一次 `python -m orchestration.watchdog`，
每次执行不常驻，仅做一次健康检查：

1. 读 `state/restart_spec.json`（不存在 → NO_ACTIVE_RUN, exit 0）。
2. 健康检查（任一失败即不健康）：
   ① 进程存活（pid）        → 死 → 按日志分类 CRASHED / OOM / NAN
   ② 日志推进（stdout size） → 停滞 > interval → HUNG
   ③ 近期日志含 NaN/OOM/Traceback → NAN / OOM / CRASHED
   ④ GPU 显存（可选信号）    → 进程活但显存 0 且日志停滞 → HUNG(gpu)
3. 健康 → 更新 `state/watchdog_state.json` 基线，exit 0。
4. 不健康 → 定位原因 → 审计事件 → 重启风暴守卫（24h ≥3 次 → RESTART_EXHAUSTED）
   → kill 旧进程 → 用 restart_spec 重建命令重启 → 更新 active_run.json pid → 重置基线。

CLI: python -m orchestration.watchdog [--framework-root .] [--interval-h 0.5] [--dry-run]
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import time
from pathlib import Path

from orchestration._common import load_json, write_json
from orchestration.registry import Registry
from orchestration.runner import Runner, classify_exit
from orchestration.schema import RunSpec, utcnow_iso

RESTART_SPEC_NAME = "restart_spec.json"
WATCHDOG_STATE_NAME = "watchdog_state.json"
MAX_RESTARTS_WINDOW_H = 24.0
MAX_RESTARTS = 3
DEFAULT_INTERVAL_H = 0.5  # 默认停滞判定阈值/调度触发间隔 = 30min（2026-08-08 定案）

# 健康检查状态
NO_ACTIVE_RUN = "NO_ACTIVE_RUN"
HEALTHY = "HEALTHY"
HUNG = "HUNG"
CRASHED = "CRASHED"
OOM = "OOM"
NAN = "NAN"
UNKNOWN = "UNKNOWN"
RESTART_EXHAUSTED = "RESTART_EXHAUSTED"


# --------------------------------------------------------------------------- #
# 进程工具（Windows / POSIX）
# --------------------------------------------------------------------------- #


def is_process_alive(pid: int | None) -> bool:
    """pid 对应进程是否存在。None/<=0 → False。

    ⚠️ Windows 下不能用 ``os.kill(pid, 0)`` 探测存活：``0 == signal.CTRL_C_EVENT``，
    会真的向子进程发送 Ctrl+C 而非探测。必须用 tasklist。
    """
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=15,
            )
            return f'"{pid}"' in out.stdout or f" {pid} " in out.stdout
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # 存在但无权限 → 视为存活
    except OSError:
        return False


def kill_process_tree(pid: int) -> bool:
    """终止进程树。Windows 用 taskkill /F /T；POSIX 用 SIGTERM。返回是否成功。"""
    if not pid or pid <= 0:
        return False
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True, timeout=30,
            )
        else:
            os.kill(pid, signal.SIGTERM)
        return True
    except Exception:
        return False


def tail_text(path: Path, n_lines: int = 20) -> str:
    """读取文件末尾 n 行（不存在返回空串）。"""
    if not path.exists():
        return ""
    try:
        return "".join(path.read_text(encoding="utf-8", errors="replace").splitlines(True)[-n_lines:])
    except Exception:
        return ""


def classify_cause(log_text: str) -> str:
    """按日志末尾分类死因：OOM / NAN / CRASHED。"""
    status, cat = classify_exit(1, False, log_text)  # exit_code 无关，仅用分类
    if cat == "CUDA_OOM":
        return OOM
    if cat in {"NAN_LOSS", "GRADIENT_EXPLOSION"}:
        return NAN
    if "traceback" in log_text.lower():
        return CRASHED
    return status  # CRASHED / COMPLETED


# --------------------------------------------------------------------------- #
# 启动记录
# --------------------------------------------------------------------------- #


def record_launch(
    spec: RunSpec,
    pid: int,
    state_dir: str | Path,
    changed_files: list[str] | None = None,
) -> None:
    """训练启动时持久化重启 spec + pid（watchdog 据此重建命令并重启）。

    ``changed_files`` 一并持久化：RESTART_EXHAUSTED 时 watchdog 据此自动回滚实验改动（MVP 3）。
    """
    d = Path(state_dir)
    d.mkdir(parents=True, exist_ok=True)
    spec_path = d / RESTART_SPEC_NAME
    existing: dict = {}
    if spec_path.exists():
        try:
            existing = load_json(spec_path)
        except Exception:
            existing = {}
    write_json(spec_path, {
        "run_spec": spec.model_dump(mode="json"),
        "pid": pid,
        "started_at": utcnow_iso(),
        "restart_count": int(existing.get("restart_count", 0)),
        "last_restart_at": existing.get("last_restart_at"),
        "changed_files": changed_files or [],
    })
    # 同步 active_run.json 的 pid（断点恢复可见）
    active = d / "active_run.json"
    if active.exists():
        try:
            run = load_json(active)
        except Exception:
            run = {}
        run["pid"] = pid
        run["last_heartbeat"] = utcnow_iso()
        write_json(active, run)


# --------------------------------------------------------------------------- #
# Watchdog
# --------------------------------------------------------------------------- #


class Watchdog:
    def __init__(self, framework_root: str | Path, interval_h: float = DEFAULT_INTERVAL_H,
                 dry_run: bool = False, registry: Registry | None = None,
                 domain_repo_root: str | Path | None = None):
        self.root = Path(framework_root)
        self.state_dir = self.root / "state"
        self.interval_s = interval_h * 3600.0
        self.dry_run = dry_run
        self.registry = registry or Registry(self.root / "registry")
        # MVP 3: RESTART_EXHAUSTED → 自动回滚的领域仓库（None 时由 RollbackDispatcher 按 policy 解析）
        self.domain_repo_root = domain_repo_root

    # -- 状态读写 ---------------------------------------------------------- #

    def _load_restart_spec(self) -> dict | None:
        p = self.state_dir / RESTART_SPEC_NAME
        if not p.exists():
            return None
        try:
            return load_json(p)
        except Exception:
            return None

    def _load_watchdog_state(self) -> dict | None:
        p = self.state_dir / WATCHDOG_STATE_NAME
        if not p.exists():
            return None
        try:
            return load_json(p)
        except Exception:
            return None

    def _save_watchdog_state(self, state: dict) -> None:
        write_json(self.state_dir / WATCHDOG_STATE_NAME, state)

    def _stdout_path(self, spec_dict: dict) -> Path:
        ws = Path(spec_dict.get("workspace", "."))
        return ws / (spec_dict.get("stdout_path") or f"logs/{spec_dict.get('experiment_id','exp')}.stdout.log")

    def _stderr_path(self, spec_dict: dict) -> Path:
        ws = Path(spec_dict.get("workspace", "."))
        return ws / (spec_dict.get("stderr_path") or f"logs/{spec_dict.get('experiment_id','exp')}.stderr.log")

    # -- 健康检查 ---------------------------------------------------------- #

    def check_health(self) -> dict:
        """返回 {status, reason, details}。不产生副作用（除更新基线由 caller 决定）。"""
        spec = self._load_restart_spec()
        if spec is None:
            return {"status": NO_ACTIVE_RUN, "reason": "no_restart_spec", "details": {}}
        spec_d = spec.get("run_spec", {})
        pid = spec.get("pid")
        exp_id = spec_d.get("experiment_id", "?")

        out_p = self._stdout_path(spec_d)
        err_p = self._stderr_path(spec_d)
        log_text = tail_text(out_p, 20) + tail_text(err_p, 20)

        # ① 进程存活
        alive = is_process_alive(pid)
        if not alive:
            cause = classify_cause(log_text)
            return {
                "status": cause, "reason": f"process_dead pid={pid}",
                "details": {"experiment_id": exp_id, "log_tail": log_text[-500:], "cause": cause},
            }

        # ② 日志推进（对比上次基线）
        now = time.time()
        size = out_p.stat().st_size if out_p.exists() else 0
        mtime = out_p.stat().st_mtime if out_p.exists() else now
        base = self._load_watchdog_state()

        if base is None or base.get("experiment_id") != exp_id or base.get("pid") != pid:
            # 首次观测 / 新 run → 记录基线，判 HEALTHY（需两次采样才能判停滞）
            self._save_watchdog_state({
                "experiment_id": exp_id, "pid": pid,
                "log_size": size, "log_mtime": mtime, "checked_at": utcnow_iso(),
            })
            return {"status": HEALTHY, "reason": "baseline_recorded", "details": {"experiment_id": exp_id}}

        stalled = size <= base.get("log_size", 0) and (now - base.get("log_mtime", now)) > self.interval_s

        # ③ 近期日志异常
        cause = classify_cause(log_text)
        if cause in (OOM, NAN) and not alive_has_new_output(base, size, mtime):
            return {
                "status": cause, "reason": f"log_signal {cause}",
                "details": {"experiment_id": exp_id, "log_tail": log_text[-500:]},
            }
        if "traceback" in log_text.lower() and not alive_has_new_output(base, size, mtime):
            return {
                "status": CRASHED, "reason": "log_traceback",
                "details": {"experiment_id": exp_id, "log_tail": log_text[-500:]},
            }

        # ④ GPU（可选信号，仅日志停滞时生效）
        gpu_details = self._gpu_mem_mb()

        if stalled:
            return {
                "status": HUNG, "reason": "log_stalled_no_progress",
                "details": {"experiment_id": exp_id, "gpu_mem_mb": gpu_details,
                            "log_size": size, "base_log_size": base.get("log_size")},
            }
        if gpu_details == 0 and size == 0 and base.get("log_size", 0) == 0:
            return {
                "status": HUNG, "reason": "gpu_idle_and_no_log",
                "details": {"experiment_id": exp_id, "gpu_mem_mb": gpu_details},
            }

        # 健康 → 推进基线
        self._save_watchdog_state({
            "experiment_id": exp_id, "pid": pid,
            "log_size": size, "log_mtime": mtime, "checked_at": utcnow_iso(),
        })
        return {"status": HEALTHY, "reason": "ok", "details": {"experiment_id": exp_id, "gpu_mem_mb": gpu_details}}

    def _gpu_mem_mb(self) -> int | None:
        """nvidia-smi 显存使用（MB）。不可用返回 None。"""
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

    # -- 重启 -------------------------------------------------------------- #

    def restart(self, spec: dict, reason: str, details: dict) -> dict:
        """kill 旧进程 → 用 run_spec 重启 → 更新 restart_spec + active_run pid + 基线。
        dry_run 模式下只返回将执行的命令，不动作。"""
        spec_d = spec.get("run_spec", {})
        old_pid = spec.get("pid")
        cmd = Runner(python_exe=os.environ.get("PYTHON", "python")).build_command(RunSpec.model_validate(spec_d))

        if self.dry_run:
            return {"status": "DRY_RUN", "reason": reason, "command": cmd,
                    "details": {**details, "old_pid": old_pid}}

        # 重启风暴守卫：24h 窗口内 ≥ MAX_RESTARTS 次 → 停
        restart_count = int(spec.get("restart_count", 0))
        last_restart_at = spec.get("last_restart_at")
        if restart_count >= MAX_RESTARTS:
            if last_restart_at and (self._now_ts() - self._iso_to_ts(last_restart_at)) < MAX_RESTARTS_WINDOW_H * 3600:
                self._audit(spec_d, "watchdog.restart_blocked", "RESTART_EXHAUSTED", reason)
                # MVP 3: 不再悬空——自动回滚实验改动（失败只审计，不阻断 watchdog）
                rollback = self._rollback_exhausted(spec, reason)
                self._set_recovery_action("RESTART_EXHAUSTED")
                return {"status": RESTART_EXHAUSTED, "reason": reason,
                        "rollback": rollback,
                        "details": {**details, "restart_count": restart_count}}

        if old_pid:
            kill_process_tree(old_pid)

        out_p = self._stdout_path(spec_d)
        err_p = self._stderr_path(spec_d)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        err_p.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            cmd, cwd=Path(spec_d.get("workspace", ".")),
            stdout=out_p.open("a", encoding="utf-8", errors="replace"),
            stderr=err_p.open("a", encoding="utf-8", errors="replace"),
        )

        new_spec = {
            "run_spec": spec_d,
            "pid": proc.pid,
            "started_at": spec.get("started_at"),
            "restart_count": restart_count + 1,
            "last_restart_at": utcnow_iso(),
            "changed_files": spec.get("changed_files") or [],
        }
        write_json(self.state_dir / RESTART_SPEC_NAME, new_spec)
        self._set_active_pid(proc.pid)
        self._save_watchdog_state({
            "experiment_id": spec_d.get("experiment_id", "?"), "pid": proc.pid,
            "log_size": 0, "log_mtime": time.time(), "checked_at": utcnow_iso(),
        })
        self._audit(spec_d, "watchdog.restart", "RESTARTED", reason, details={"old_pid": old_pid, "new_pid": proc.pid})
        return {"status": "RESTARTED", "reason": reason, "new_pid": proc.pid, "details": details}

    # -- 审计 / 状态同步 --------------------------------------------------- #

    def _audit(self, spec_d: dict, tool: str, result_status: str, reason: str,
               details: dict | None = None) -> None:
        try:
            self.registry.append_event({
                "experiment_id": spec_d.get("experiment_id"),
                "role": "watchdog",
                "tool": tool,
                "arguments_hash": reason[:80],
                "result_status": result_status,
                "duration_ms": 0,
            })
        except Exception:
            pass  # 审计失败不阻断 watchdog

    def _set_active_pid(self, pid: int) -> None:
        active = self.state_dir / "active_run.json"
        if active.exists():
            try:
                run = load_json(active)
            except Exception:
                run = {}
            run["pid"] = pid
            run["last_heartbeat"] = utcnow_iso()
            write_json(active, run)

    def _set_recovery_action(self, action: str) -> None:
        active = self.state_dir / "active_run.json"
        if active.exists():
            try:
                run = load_json(active)
            except Exception:
                run = {}
            run["recovery_action"] = action
            write_json(active, run)

    # -- MVP 3: RESTART_EXHAUSTED 自动回滚 ---------------------------------- #

    def _rollback_exhausted(self, spec: dict, reason: str) -> dict:
        """RESTART_EXHAUSTED → dispatch_rollback(source="watchdog") 自动回滚实验改动。

        - 回滚/参数缺失等任何异常只审计不阻断（watchdog 绝不 crash）。
        - ROLLED_BACK / NOOP（已回滚/已耗尽幂等）→ 清理 restart_spec，run 终结；
          失败保留 restart_spec 供诊断，下次触发时按幂等守卫收敛。
        """
        spec_d = spec.get("run_spec", {})
        try:
            from orchestration.rollback_dispatcher import RollbackDispatcher

            rpt = RollbackDispatcher(self.root, domain_repo_root=self.domain_repo_root).dispatch_rollback(
                experiment_id=spec_d.get("experiment_id"),
                reason=f"watchdog RESTART_EXHAUSTED: {reason}",
                source="watchdog",
                changed_files=spec.get("changed_files") or [],
                max_retries=3, retry_delay_s=0.0,
            )
        except Exception as exc:  # 回滚失败/参数缺失不阻断 watchdog
            self._audit(spec_d, "watchdog.rollback_error", "ROLLBACK_ERROR", f"{reason}: {exc}")
            return {"status": "ROLLBACK_ERROR", "detail": str(exc)}
        if rpt["status"] in ("ROLLED_BACK", "NOOP"):
            self._clear_restart_spec()
        else:
            self._audit(spec_d, "watchdog.rollback_failed", rpt["status"], reason)
        return rpt

    def _clear_restart_spec(self) -> None:
        """run 已终结：清空重启 spec + watchdog 基线（watchdog 不再重启/监控）。"""
        for name in (RESTART_SPEC_NAME, WATCHDOG_STATE_NAME):
            try:
                (self.state_dir / name).unlink()
            except FileNotFoundError:
                pass

    # -- 主入口 ------------------------------------------------------------ #

    def run_once(self) -> dict:
        health = self.check_health()
        status = health["status"]
        if status == HEALTHY:
            return {"status": HEALTHY, "action": "none", "reason": health["reason"],
                    "details": health["details"]}
        if status == NO_ACTIVE_RUN:
            return {"status": NO_ACTIVE_RUN, "action": "none", "reason": health["reason"],
                    "details": health["details"]}
        # 不健康 → 重启（dry_run 只预览）
        spec = self._load_restart_spec()
        if spec is None:
            return {"status": NO_ACTIVE_RUN, "action": "none", "reason": "no_restart_spec", "details": {}}
        return self.restart(spec, reason=health["reason"], details=health["details"])

    @staticmethod
    def _now_ts() -> float:
        return time.time()

    @staticmethod
    def _iso_to_ts(iso: str) -> float:
        try:
            from datetime import datetime
            return datetime.fromisoformat(iso).timestamp()
        except Exception:
            return 0.0


def alive_has_new_output(base: dict, size: int, mtime: float) -> bool:
    """进程存活且日志有新增输出（size/mtime 相对基线有变化）。"""
    return size > base.get("log_size", 0) or mtime > base.get("log_mtime", 0)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="model-optimize-loop 心跳 watchdog（30min 调度触发，低预算）")
    parser.add_argument("--framework-root", default=".", help="框架根目录（默认当前目录）")
    parser.add_argument("--interval-h", type=float, default=DEFAULT_INTERVAL_H,
                        help="停滞判定阈值（小时，默认 0.5=30min）")
    parser.add_argument("--dry-run", action="store_true", help="只检查并打印，不杀进程不重启")
    args = parser.parse_args(argv)

    wd = Watchdog(args.framework_root, interval_h=args.interval_h, dry_run=args.dry_run)
    report = wd.run_once()
    import json
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0 if report["status"] in (HEALTHY, NO_ACTIVE_RUN) else 0


if __name__ == "__main__":
    raise SystemExit(main())
