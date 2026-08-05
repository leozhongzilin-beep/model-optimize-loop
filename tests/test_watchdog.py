"""M13 watchdog 测试 — 真实子进程模式（同 test_runner.py）。

覆盖：健康 / 崩溃重启 / 挂起 / NaN·OOM 分类 / 无活跃 run / 重启风暴 / dry-run 无副作用。
"""

import json
import time
from pathlib import Path

from orchestration.runner import Runner
from orchestration.schema import RunSpec
from orchestration.watchdog import (
    Watchdog,
    classify_cause,
    is_process_alive,
    record_launch,
    CRASHED,
    HEALTHY,
    HUNG,
    NAN,
    NO_ACTIVE_RUN,
    OOM,
    RESTART_EXHAUSTED,
)
from orchestration.registry import Registry


def write_script(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return p


def make_spec(tmp_path, entrypoint="train.py", experiment_id="EXP-WD-001", **kw) -> RunSpec:
    return RunSpec(
        experiment_id=experiment_id,
        workspace=str(tmp_path),
        entrypoint=entrypoint,
        backend="local",
        stdout_path="logs/wd.stdout.log",
        stderr_path="logs/wd.stderr.log",
        **kw,
    )


def make_state_dir(tmp_path) -> Path:
    """创建框架 state/ 目录并写入一个初始 active_run.json（watchdog 读 framework_root/state/）。"""
    d = tmp_path / "state"
    d.mkdir(parents=True, exist_ok=True)
    active = d / "active_run.json"
    if not active.exists():
        active.write_text(json.dumps({"experiment_id": "EXP-WD-001", "pid": None}), encoding="utf-8")
    return d


def watchdog(tmp_path, interval_h=0.0, dry_run=False) -> Watchdog:
    make_state_dir(tmp_path)
    return Watchdog(tmp_path, interval_h=interval_h, dry_run=dry_run,
                    registry=Registry(tmp_path / "registry"))


class TestClassifyCause:
    def test_oom(self):
        assert classify_cause("RuntimeError: CUDA out of memory.") == OOM

    def test_nan(self):
        assert classify_cause("train loss = nan") == NAN

    def test_crash(self):
        assert classify_cause("Traceback (most recent call last):\nValueError") == CRASHED

    def test_empty_returns_crashed(self):
        assert classify_cause("") == "CRASHED"


class TestProcessAlive:
    def test_dead_pid(self):
        assert is_process_alive(None) is False
        assert is_process_alive(99999999) is False


class TestRecordLaunch:
    def test_writes_restart_spec_and_active_pid(self, tmp_path):
        spec = make_spec(tmp_path)
        d = make_state_dir(tmp_path)

        record_launch(spec, pid=12345, state_dir=d)

        restart = json.loads((d / "restart_spec.json").read_text(encoding="utf-8"))
        assert restart["pid"] == 12345
        assert restart["run_spec"]["experiment_id"] == "EXP-WD-001"
        assert restart["restart_count"] == 0
        active_after = json.loads((d / "active_run.json").read_text(encoding="utf-8"))
        assert active_after["pid"] == 12345


class TestNoActiveRun:
    def test_no_restart_spec(self, tmp_path):
        report = watchdog(tmp_path).run_once()
        assert report["status"] == NO_ACTIVE_RUN
        assert report["action"] == "none"


class TestHealthy:
    def test_healthy_no_restart(self, tmp_path):
        # 持续写日志的脚本（写入几秒后退出）
        write_script(tmp_path, "train.py", (
            "import time,sys\n"
            "with open('logs/wd.stdout.log','a') as f:\n"
            "    for i in range(5):\n"
            "        f.write(f'epoch {i} ok\\n'); f.flush(); time.sleep(0.3)\n"
        ))
        spec = make_spec(tmp_path)
        d = make_state_dir(tmp_path)
        pid = Runner().launch_detached(spec, state_dir=str(d))
        time.sleep(0.6)  # 等第一行日志写入
        wd = watchdog(tmp_path, interval_h=0.0)
        report = wd.run_once()
        assert report["status"] == HEALTHY, report
        # 不重启：restart_count 仍 0
        restart = json.loads((d / "restart_spec.json").read_text(encoding="utf-8"))
        assert restart["restart_count"] == 0
        time.sleep(1.2)
        assert is_process_alive(pid) is False  # 脚本已自然退出


class TestCrashRestart:
    def test_crashed_triggers_restart(self, tmp_path):
        # 秒退脚本（模拟崩溃）：进程立即退出且无日志 → CRASHED
        write_script(tmp_path, "train.py", "import sys; sys.exit(3)")
        spec = make_spec(tmp_path)
        d = make_state_dir(tmp_path)
        pid = Runner().launch_detached(spec, state_dir=str(d))
        time.sleep(1.0)
        assert is_process_alive(pid) is False

        wd = watchdog(tmp_path, interval_h=0.0)
        report = wd.run_once()
        assert report["status"] == "RESTARTED", report
        assert report["new_pid"] is not None

        restart = json.loads((d / "restart_spec.json").read_text(encoding="utf-8"))
        assert restart["restart_count"] == 1
        # 审计事件已记录
        events = (tmp_path / "registry" / "events.jsonl").read_text(encoding="utf-8")
        assert "watchdog.restart" in events


class TestHungDetection:
    def test_log_stalled_marks_hung(self, tmp_path):
        # 挂起脚本：进程活着但不再写日志
        write_script(tmp_path, "train.py", (
            "import time,sys\n"
            "with open('logs/wd.stdout.log','a') as f:\n"
            "    f.write('epoch 0\\n'); f.flush()\n"
            "time.sleep(300)\n"  # 挂起
        ))
        spec = make_spec(tmp_path)
        d = make_state_dir(tmp_path)
        pid = Runner().launch_detached(spec, state_dir=str(d))
        time.sleep(0.8)
        # 首次观测 → 记录基线 → HEALTHY
        wd = watchdog(tmp_path, interval_h=0.0002)  # 0.72s 停滞阈值
        first = wd.run_once()
        assert first["status"] == HEALTHY, first
        # 等停滞超过 interval → HUNG → 重启
        time.sleep(1.2)
        report = wd.run_once()
        assert report["status"] == "RESTARTED", report
        assert report["reason"] == "log_stalled_no_progress"
        assert is_process_alive(pid) is False  # 旧进程已 kill


class TestDryRun:
    def test_dry_run_no_side_effect(self, tmp_path):
        write_script(tmp_path, "train.py", "import sys; sys.exit(3)")
        spec = make_spec(tmp_path)
        d = make_state_dir(tmp_path)
        Runner().launch_detached(spec, state_dir=str(d))
        time.sleep(1.0)

        wd = watchdog(tmp_path, interval_h=0.0, dry_run=True)
        report = wd.run_once()
        assert report["status"] == "DRY_RUN"
        assert "train.py" in " ".join(report["command"])
        # 未杀进程、未改 restart_count
        restart = json.loads((d / "restart_spec.json").read_text(encoding="utf-8"))
        assert restart["restart_count"] == 0


class TestRestartStorm:
    def test_storm_guard_blocks(self, tmp_path):
        write_script(tmp_path, "train.py", "import sys; sys.exit(3)")
        spec = make_spec(tmp_path)
        d = make_state_dir(tmp_path)
        Runner().launch_detached(spec, state_dir=str(d))
        time.sleep(1.0)

        # 直接伪造 restart_count=3 + 最近重启时间 → 触发风暴守卫
        spec_path = d / "restart_spec.json"
        data = json.loads(spec_path.read_text(encoding="utf-8"))
        data["restart_count"] = 3
        data["last_restart_at"] = "2026-08-05T00:00:00+00:00"
        spec_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        report = watchdog(tmp_path, interval_h=0.0).run_once()
        assert report["status"] == RESTART_EXHAUSTED
        active = json.loads((d / "active_run.json").read_text(encoding="utf-8"))
        assert active["recovery_action"] == "RESTART_EXHAUSTED"
