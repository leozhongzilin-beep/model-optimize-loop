"""M13 watchdog 测试 — 真实子进程模式（同 test_runner.py）。

覆盖：健康 / 崩溃重启 / 挂起 / NaN·OOM 分类 / 无活跃 run / 重启风暴 / dry-run 无副作用。
"""

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from orchestration.registry import Registry
from orchestration.runner import Runner
from orchestration.schema import ExperimentRecord, RunSpec
from orchestration.state_manager import StateManager
from orchestration.watchdog import (
    CRASHED,
    HEALTHY,
    NAN,
    NO_ACTIVE_RUN,
    OOM,
    RESTART_EXHAUSTED,
    Watchdog,
    classify_cause,
    is_process_alive,
    record_launch,
)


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


def watchdog(tmp_path, interval_h=0.0, dry_run=False, domain_repo_root=None) -> Watchdog:
    make_state_dir(tmp_path)
    return Watchdog(tmp_path, interval_h=interval_h, dry_run=dry_run,
                    registry=Registry(tmp_path / "registry"),
                    domain_repo_root=domain_repo_root)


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


class TestDefaultInterval:
    """默认停滞判定间隔 = 30min（2026-08-08 定案：定时监控 1h → 30min）。"""

    def test_watchdog_default_interval_is_30_minutes(self, tmp_path):
        make_state_dir(tmp_path)
        wd = Watchdog(tmp_path)  # 不显式传 interval_h → 用默认
        assert wd.interval_s == 1800.0

    def test_cli_default_interval_is_half_hour(self):
        # CLI --interval-h 默认 0.5h（与类默认一致，避免漂移）
        from orchestration.watchdog import DEFAULT_INTERVAL_H
        assert DEFAULT_INTERVAL_H == 0.5


class TestRestartStorm:
    def test_storm_guard_blocks(self, tmp_path):
        write_script(tmp_path, "train.py", "import sys; sys.exit(3)")
        spec = make_spec(tmp_path)
        d = make_state_dir(tmp_path)
        Runner().launch_detached(spec, state_dir=str(d))
        time.sleep(1.0)

        # 直接伪造 restart_count=3 + 最近重启时间 → 触发风暴守卫
        # （last_restart_at 必须相对当前时间，守卫是 24h 滚动窗口；绝对日期会随日期流逝过期）
        spec_path = d / "restart_spec.json"
        data = json.loads(spec_path.read_text(encoding="utf-8"))
        data["restart_count"] = 3
        data["last_restart_at"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        spec_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        report = watchdog(tmp_path, interval_h=0.0).run_once()
        assert report["status"] == RESTART_EXHAUSTED
        active = json.loads((d / "active_run.json").read_text(encoding="utf-8"))
        assert active["recovery_action"] == "RESTART_EXHAUSTED"


class TestRestartExhaustedRollback:
    """Milestone 2 MVP 3: RESTART_EXHAUSTED → 不再悬空，自动回滚实验改动（source=watchdog）。

    真实 git 域 + 未提交改动 + 崩溃 + 重启风暴 → watchdog 触发 dispatch_rollback：
    git 还原 + registry ROLLED_BACK + restart_spec 清理 + recovery_action 保持 RESTART_EXHAUSTED。
    """

    def test_exhausted_triggers_rollback_inplace(self, tmp_path, git_tmp_domain):
        reg = Registry(tmp_path / "registry")
        reg.insert_experiment(ExperimentRecord(
            experiment_id="EXP-WD-RO", goal_id="GOAL-ILT-001",
            type="LOSS_CHANGE", status="RUNNING",
        ))
        # active_run 处于 RUN_TRAINING（ROLLBACK 合法源）
        d = tmp_path / "state"
        sm = StateManager(d)
        sm.transition("PREFLIGHT_REVIEW", "RUN_TRAINING", {"experiment_id": "EXP-WD-RO"})

        # 在 git 域制造未提交改动（应被回滚到 baseline）
        (git_tmp_domain / "dev" / "KAUNetILT.py").write_text(
            "class KAUNetILT:\n    pass\n# tampered\n", encoding="utf-8"
        )
        # 秒退训练脚本（工作区 = git 域）
        write_script(git_tmp_domain, "train.py", "import sys; sys.exit(3)")
        spec = make_spec(git_tmp_domain, experiment_id="EXP-WD-RO")
        Runner().launch_detached(spec, state_dir=str(d), changed_files=["dev/KAUNetILT.py"])
        time.sleep(1.0)
        assert "changed_files" in json.loads((d / "restart_spec.json").read_text(encoding="utf-8"))

        # 伪造重启风暴：restart_count=3 + 24h 滚动窗口内
        spec_path = d / "restart_spec.json"
        data = json.loads(spec_path.read_text(encoding="utf-8"))
        data["restart_count"] = 3
        data["last_restart_at"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        spec_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        wd = Watchdog(tmp_path, interval_h=0.0, domain_repo_root=git_tmp_domain, registry=reg)
        report = wd.run_once()
        assert report["status"] == RESTART_EXHAUSTED
        assert report["rollback"]["status"] == "ROLLED_BACK"
        assert report["rollback"]["source"] == "watchdog"
        assert report["rollback"]["mode"] == "inplace"
        # git 改动已还原到 baseline
        assert (git_tmp_domain / "dev" / "KAUNetILT.py").read_text(encoding="utf-8") == (
            "class KAUNetILT:\n    pass\n"
        )
        # registry 已记账 ROLLED_BACK
        assert reg.get_experiment("EXP-WD-RO")["status"] == "ROLLED_BACK"
        # run 已终结：restart_spec 清理，watchdog 不再重启
        assert not (d / "restart_spec.json").exists()
        # recovery_action 保持 RESTART_EXHAUSTED（转人工信号，即使回滚成功）
        active = json.loads((d / "active_run.json").read_text(encoding="utf-8"))
        assert active["recovery_action"] == "RESTART_EXHAUSTED"
