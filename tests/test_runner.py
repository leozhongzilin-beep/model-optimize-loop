"""M8 runner 测试 (PRD §6 M8)。"""

import re

from orchestration.runner import Runner, classify_exit
from orchestration.schema import RunSpec

SUCCESS_LOG = "[Initialized]: L2 10000; PVBand 200; EPE 5.6; Runtime: 0.42s; Shots: 10\n"
CRASH_LOG = "some traceback happened\n"


def parse_metrics(text: str) -> dict | None:
    m = re.search(r"EPE\s+([\d.]+)", text)
    return {"EPE": float(m.group(1))} if m else None


def write_script(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return p


def spec(tmp_path, entrypoint="train.py", backend="local", **kw) -> RunSpec:
    return RunSpec(
        experiment_id="EXP-0042",
        workspace=str(tmp_path),
        entrypoint=entrypoint,
        backend=backend,
        **kw,
    )


class TestClassify:
    def test_completed(self):
        assert classify_exit(0, False, SUCCESS_LOG) == ("COMPLETED", None)

    def test_crash(self):
        assert classify_exit(1, False, CRASH_LOG) == ("CRASHED", "PROCESS_CRASH")

    def test_timeout(self):
        assert classify_exit(-9, True, "") == ("TIMEOUT", "TIMEOUT")

    def test_oom(self):
        assert classify_exit(1, False, "RuntimeError: CUDA out of memory.")[0] == "OOM"
        assert classify_exit(1, False, "RuntimeError: CUDA out of memory.")[1] == "CUDA_OOM"

    def test_nan(self):
        assert classify_exit(0, False, "train loss = nan\n")[1] == "NAN_LOSS"

    def test_gradient_explosion(self):
        assert classify_exit(0, False, "grad_norm: inf\n")[1] == "GRADIENT_EXPLOSION"


class TestCommandConstruction:
    def test_local_command(self, tmp_path):
        r = Runner(python_exe="python")
        cmd = r.build_command(spec(tmp_path, config="cfg.json", command_args=["-n", "2"]))
        assert cmd[0] == "python"
        assert cmd[1].endswith("train.py")
        assert "--config" in cmd
        assert "cfg.json" in cmd

    def test_ssh_command(self, tmp_path):
        r = Runner(python_exe="python")
        cmd = r.build_command(
            spec(tmp_path, backend="ssh", ssh_host="gpu1", ssh_user="ly",
                 remote_path="/mnt/d/codes/lithobench-main")
        )
        assert cmd[0] == "ssh"
        assert cmd[1] == "ly@gpu1"
        assert "/mnt/d/codes/lithobench-main" in cmd[2]

    def test_ssh_requires_host(self, tmp_path):
        r = Runner()
        try:
            r.build_command(spec(tmp_path, backend="ssh"))
            assert False, "should raise"
        except ValueError:
            pass


class TestRunLocal:
    def test_success_with_metrics(self, tmp_path):
        write_script(tmp_path, "train.py", f"print({SUCCESS_LOG!r})")
        r = Runner(parse_metrics=parse_metrics)
        result = r.run(spec(tmp_path))
        assert result.status == "COMPLETED"
        assert result.metrics == {"EPE": 5.6}
        assert result.stdout_path is not None

    def test_crash(self, tmp_path):
        write_script(tmp_path, "train.py", "import sys; print('boom'); sys.exit(3)")
        r = Runner(parse_metrics=parse_metrics)
        result = r.run(spec(tmp_path))
        assert result.status == "CRASHED"
        assert result.exit_code == 3

    def test_timeout(self, tmp_path):
        write_script(tmp_path, "train.py", "import time; time.sleep(30)")
        r = Runner(parse_metrics=parse_metrics)
        result = r.run(spec(tmp_path, resource_limits={"timeout_seconds": 1}))
        assert result.status == "TIMEOUT"

    def test_invalid_when_no_metrics_parsed(self, tmp_path):
        write_script(tmp_path, "train.py", "print('no metrics here')")
        r = Runner(parse_metrics=parse_metrics)
        result = r.run(spec(tmp_path))
        assert result.status == "INVALID"
        assert result.error_category == "METRIC_PARSE_FAILURE"

    def test_audit_recorded_when_registry_present(self, tmp_path):
        from orchestration.registry import Registry

        write_script(tmp_path, "train.py", f"print({SUCCESS_LOG!r})")
        reg = Registry(tmp_path / "registry")
        r = Runner(parse_metrics=parse_metrics, registry=reg)
        r.run(spec(tmp_path))
        lines = reg.events_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1
        assert "run.local" in lines[0]
