"""A2: preflight / context_builder CLI 入口测试（CLAUDE.md 引用的 python -m 命令）。"""

import json

from orchestration.context_builder import main as context_main
from orchestration.preflight import main as preflight_main


def _write_goal_state(tmp_framework) -> None:
    (tmp_framework / "state" / "research_goal.json").write_text(
        json.dumps(
            {
                "goal_id": "GOAL-ILT-001",
                "title": "降低 EPE",
                "domain": "ai_ilt",
                "primary_metric": {"name": "EPE", "direction": "minimize", "target": 5.0},
            }
        ),
        encoding="utf-8",
    )
    (tmp_framework / "state" / "research_state.json").write_text(
        json.dumps({"goal_id": "GOAL-ILT-001"}),
        encoding="utf-8",
    )


def _write_plan(tmp_path, **overrides):
    data = {
        "experiment_id": "EXP-0042",
        "goal_id": "GOAL-ILT-001",
        "type": "LOSS_CHANGE",
        "risk_level": "L2",
        "changes": {"loss.weight": 0.1},
        "changed_files": ["losses/corner_loss.py"],
        "hypothesis": "corner-aware loss 降低 EPE",
    }
    data.update(overrides)
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def _pre_args(tmp_framework, tmp_domain, extra=()):
    return [
        "--framework-root", str(tmp_framework),
        "--domain-root", str(tmp_domain),
        *extra,
    ]


class TestPreflightCli:
    def test_check_manifest_exit_0(self, tmp_framework, tmp_domain):
        code = preflight_main(_pre_args(tmp_framework, tmp_domain, ["--check-manifest"]))
        assert code == 0

    def test_plan_pass_exit_0(self, tmp_framework, tmp_domain, tmp_path):
        plan = _write_plan(tmp_path)
        code = preflight_main(_pre_args(tmp_framework, tmp_domain, ["--plan", str(plan)]))
        assert code == 0

    def test_plan_immutable_violation_exit_1(self, tmp_framework, tmp_domain, tmp_path):
        plan = _write_plan(tmp_path)
        code = preflight_main(
            _pre_args(
                tmp_framework,
                tmp_domain,
                ["--plan", str(plan), "--changed-files", "lithobench/evaluate.py"],
            )
        )
        assert code == 1

    def test_no_args_prints_help_exit_2(self):
        assert preflight_main([]) == 2


class TestContextBuilderCli:
    def test_generates_bundle(self, tmp_framework):
        _write_goal_state(tmp_framework)
        code = context_main(["--framework-root", str(tmp_framework)])
        assert code == 0
        bundle = tmp_framework / "state" / "context_bundle.md"
        assert bundle.exists()
        text = bundle.read_text(encoding="utf-8")
        assert "GOAL-ILT-001" in text
        assert "EPE" in text

    def test_missing_goal_exit_2(self, tmp_framework):
        code = context_main(["--framework-root", str(tmp_framework)])
        assert code == 2
