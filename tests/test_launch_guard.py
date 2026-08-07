"""launch_guard — GPU 进程启动前守卫测试 (2026-08-08)。

覆盖：无遗留 → CLEAN / 遗留活 pid → kill+audit / 同 pid 去重 / 死 pid 不 kill /
CLEANUP_FAILED / GPU_WARN / 低显存无警告 / launch_detached 集成 + guard=False。
全部用注入的 fake alive/kill/gpu_sampler，不真调 tasklist/nvidia-smi。
"""

import json
import subprocess
import sys
from pathlib import Path

from orchestration.launch_guard import GPU_MEM_WARN_MB, pre_launch_guard
from orchestration.registry import Registry
from orchestration.runner import Runner
from orchestration.schema import RunSpec
from orchestration.watchdog import is_process_alive, kill_process_tree


def make_state(tmp_path) -> Path:
    d = tmp_path / "state"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_pid_file(d: Path, name: str, pid: int):
    (d / name).write_text(json.dumps({"pid": pid}), encoding="utf-8")


def write_restart_spec(d: Path, pid: int):
    (d / "restart_spec.json").write_text(
        json.dumps({"run_spec": {"experiment_id": "EXP-0001"}, "pid": pid}),
        encoding="utf-8",
    )


class TestCleanState:
    def test_no_state_files_returns_clean(self, tmp_path):
        d = make_state(tmp_path)
        # gpu_sampler 注入 None（模拟无 GPU），使测试确定性——真实机器 nvidia-smi 可能返回 0
        report = pre_launch_guard(d, gpu_sampler=lambda: None)
        assert report["status"] == "CLEAN"
        assert report["cleaned_pids"] == []
        assert report["gpu_memory_used_mb"] is None
        assert report["warnings"] == []

    def test_state_files_present_no_pid_returns_clean(self, tmp_path):
        d = make_state(tmp_path)
        (d / "restart_spec.json").write_text(json.dumps({"run_spec": {}}), encoding="utf-8")
        (d / "active_run.json").write_text(json.dumps({"experiment_id": "EXP-0001"}), encoding="utf-8")
        report = pre_launch_guard(d, gpu_sampler=lambda: None)
        assert report["status"] == "CLEAN"
        assert report["cleaned_pids"] == []


def alive_factory(alive_pids: set[int]):
    return lambda pid: pid in alive_pids


def killed_sink(alive_pids: set[int] | None = None) -> tuple[callable, callable, dict]:
    """联动 alive/kill fake：kill 成功后进程不再存活（更真实语义）。

    返回 (alive, kill, state)；state["alive"] 是当前存活集合，kill 会从中移除。
    测试默认构造：``alive, kill, state = killed_sink({4242})``。
    """
    state = {"killed": [], "alive": set(alive_pids or ())}

    def alive(pid: int | None) -> bool:
        return pid in state["alive"]

    def kill(pid: int) -> bool:
        state["killed"].append(pid)
        state["alive"].discard(pid)
        return True

    return alive, kill, state


class TestCleanupAlive:
    def test_restart_spec_alive_pid_killed_and_audited(self, tmp_path):
        d = make_state(tmp_path)
        write_restart_spec(d, 4242)
        reg = Registry(tmp_path / "reg")
        alive, kill, state = killed_sink({4242})
        report = pre_launch_guard(
            d, registry=reg, alive=alive, kill=kill, gpu_sampler=lambda: None,
        )
        assert report["status"] == "CLEANED"
        assert report["cleaned_pids"] == [4242]
        assert state["killed"] == [4242]
        # audit 事件已记录（role=launch_guard）
        events = (tmp_path / "reg" / "events.jsonl").read_text(encoding="utf-8")
        assert '"role": "launch_guard"' in events
        assert '"result_status": "CLEANED"' in events

    def test_active_run_alive_pid_killed_when_restart_spec_missing(self, tmp_path):
        d = make_state(tmp_path)
        write_pid_file(d, "active_run.json", 777)
        alive, kill, state = killed_sink({777})
        report = pre_launch_guard(
            d, alive=alive, kill=kill, gpu_sampler=lambda: None,
        )
        assert report["status"] == "CLEANED"
        assert report["cleaned_pids"] == [777]
        assert state["killed"] == [777]

    def test_same_pid_in_both_files_killed_once(self, tmp_path):
        d = make_state(tmp_path)
        write_restart_spec(d, 111)
        write_pid_file(d, "active_run.json", 111)
        alive, kill, state = killed_sink({111})
        report = pre_launch_guard(
            d, alive=alive, kill=kill, gpu_sampler=lambda: None,
        )
        assert report["status"] == "CLEANED"
        assert report["cleaned_pids"] == [111]
        assert state["killed"] == [111]  # 去重：只 kill 一次

    def test_dead_pid_not_killed(self, tmp_path):
        d = make_state(tmp_path)
        write_restart_spec(d, 999)
        alive, kill, state = killed_sink()
        report = pre_launch_guard(
            d, alive=alive, kill=kill, gpu_sampler=lambda: None,
        )
        assert report["status"] == "CLEAN"
        assert report["cleaned_pids"] == []
        assert state["killed"] == []


class TestCleanupFailure:
    def test_kill_failed_marks_cleanup_failed(self, tmp_path):
        d = make_state(tmp_path)
        write_restart_spec(d, 555)
        alive, _, _ = killed_sink({555})
        report = pre_launch_guard(
            d, alive=alive, kill=lambda pid: False, gpu_sampler=lambda: None,
        )
        assert report["status"] == "CLEANUP_FAILED"
        assert report["cleaned_pids"] == []
        assert any("kill 失败" in w for w in report["warnings"])

    def test_kill_true_but_still_alive_marks_cleanup_failed(self, tmp_path):
        # MEDIUM（code-reviewer）：Windows 下 taskkill 返回 0 但进程可能没死，
        # kill() 声称成功 → 必须用 alive 复验；仍存活 → 归 fail_pids（防误报 CLEANED）。
        d = make_state(tmp_path)
        write_restart_spec(d, 888)
        report = pre_launch_guard(
            d,
            alive=lambda pid: True,  # 复验仍存活：kill 实际没成功
            kill=lambda pid: True,
            gpu_sampler=lambda: None,
        )
        assert report["status"] == "CLEANUP_FAILED"
        assert report["cleaned_pids"] == []
        assert any("kill 后仍存活" in w for w in report["warnings"])


class TestGpuWarn:
    def test_high_gpu_mem_no_known_process_warns(self, tmp_path):
        d = make_state(tmp_path)
        report = pre_launch_guard(
            d, gpu_sampler=lambda: GPU_MEM_WARN_MB + 1,
        )
        assert report["status"] == "GPU_WARN"
        assert report["gpu_memory_used_mb"] == GPU_MEM_WARN_MB + 1
        assert any("GPU 显存占用" in w for w in report["warnings"])

    def test_high_gpu_mem_with_cleanup_not_gpu_warn(self, tmp_path):
        # 清理了已知进程 → 不标 GPU_WARN；但清理后显存仍高 = 存在未记录的
        # 第二 GPU 消费者，warning 仍记录归因（code-reviewer LOW 修复）
        d = make_state(tmp_path)
        write_restart_spec(d, 313)
        alive, kill, _ = killed_sink({313})
        report = pre_launch_guard(
            d, alive=alive, kill=kill,
            gpu_sampler=lambda: GPU_MEM_WARN_MB + 1,
        )
        assert report["status"] == "CLEANED"
        assert any("未记录的" in w for w in report["warnings"])

    def test_low_gpu_mem_no_warning(self, tmp_path):
        d = make_state(tmp_path)
        report = pre_launch_guard(d, gpu_sampler=lambda: 1024)
        assert report["status"] == "CLEAN"
        assert report["gpu_memory_used_mb"] == 1024
        assert report["warnings"] == []

    def test_gpu_unavailable_no_warning(self, tmp_path):
        d = make_state(tmp_path)
        report = pre_launch_guard(d, gpu_sampler=lambda: None)
        assert report["status"] == "CLEAN"
        assert report["gpu_memory_used_mb"] is None


# --------------------------------------------------------------------------- #
# 集成：launch_detached 在 Popen 前调用真实 pre_launch_guard
# --------------------------------------------------------------------------- #


def _sleep_proc() -> subprocess.Popen:
    """真实遗留训练进程（长睡，模拟未清干净的上一轮）。"""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _run_spec(tmp_path, entrypoint="train.py") -> RunSpec:
    return RunSpec(
        experiment_id="EXP-0042", workspace=str(tmp_path),
        entrypoint=entrypoint, backend="local",
    )


def _marker_train_script(tmp_path, marker: Path) -> None:
    (tmp_path / "train.py").write_text(
        f"import pathlib; pathlib.Path({str(marker)!r}).write_text('started')\n"
        "import time; time.sleep(120)\n",
        encoding="utf-8",
    )


class TestLaunchDetachedGuard:
    """集成（真实子进程）：launch_detached 在 Popen 前跑守卫，先清遗留再启动。"""

    def test_kills_leftover_before_new_launch(self, tmp_path):
        d = make_state(tmp_path)
        leftover = _sleep_proc()
        try:
            write_restart_spec(d, leftover.pid)
            marker = tmp_path / "marker.txt"
            _marker_train_script(tmp_path, marker)
            r = Runner(python_exe=sys.executable)
            new_pid = r.launch_detached(_run_spec(tmp_path), state_dir=str(d))
            try:
                # 先清理：遗留进程已被 kill（taskkill 同步完成）
                leftover.wait(timeout=10)
                assert not is_process_alive(leftover.pid)
                # 再启动：新进程存活
                assert is_process_alive(new_pid)
                # restart_spec 被新高 pid 覆盖（供 watchdog 跟踪新 run）
                spec_data = json.loads((d / "restart_spec.json").read_text(encoding="utf-8"))
                assert spec_data["pid"] == new_pid
                assert spec_data["pid"] != leftover.pid
            finally:
                kill_process_tree(new_pid)
        finally:
            kill_process_tree(leftover.pid)

    def test_guard_false_skips_cleanup(self, tmp_path):
        d = make_state(tmp_path)
        leftover = _sleep_proc()
        try:
            write_restart_spec(d, leftover.pid)
            marker = tmp_path / "marker.txt"
            _marker_train_script(tmp_path, marker)
            r = Runner(python_exe=sys.executable)
            new_pid = r.launch_detached(_run_spec(tmp_path), state_dir=str(d), guard=False)
            try:
                # guard 被禁用：遗留进程保持存活（未被清理）
                assert is_process_alive(leftover.pid)
                # 新进程照样启动
                assert is_process_alive(new_pid)
            finally:
                kill_process_tree(new_pid)
        finally:
            kill_process_tree(leftover.pid)
