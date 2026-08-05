"""Loop 模拟验证：两轮循环 + 路径矩阵。训练全部由假脚本模拟，逐环节断言。"""

from orchestration.registry import Registry
from orchestration.runner import Runner
from orchestration.schema import RunSpec
from domain_adapters.ai_ilt.metric_parser import parse_stdout
from tests.loop_harness import write_fake_train


def test_fake_train_parses_metrics(tmp_framework, tmp_domain):
    """假脚本被真实 subprocess 执行 → parse_stdout 解析出脚本化指标。"""
    write_fake_train(tmp_domain)
    reg = Registry(tmp_framework / "registry")
    spec = RunSpec(
        experiment_id="EXP-SMOKE", workspace=str(tmp_domain), entrypoint="dev/train_fake.py",
        command_args=["--epe", "9.8", "--l2", "42364", "--pvb", "44715"],
        stdout_path=str(tmp_framework / "logs" / "smoke.stdout.log"),
        stderr_path=str(tmp_framework / "logs" / "smoke.stderr.log"),
    )
    result = Runner(parse_metrics=parse_stdout, registry=reg).run(spec)
    assert result.status == "COMPLETED"
    assert result.metrics["EPE"] == 9.8
    assert result.metrics["L2"] == 42364.0
    assert result.metrics["PVB"] == 44715.0
    assert result.metrics["runtime_s"] == 0.42
