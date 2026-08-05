"""M2 policy_engine 测试 (PRD §6 M2)。"""

import json

from orchestration.policy_engine import PolicyEngine
from orchestration.schema import ResearchGoal


def _goal() -> ResearchGoal:
    return ResearchGoal(
        goal_id="GOAL-ILT-001",
        title="降低 EPE",
        domain="ai_ilt",
        primary_metric={"name": "EPE", "direction": "minimize", "target": 5.0},
        secondary_metrics=[
            {"name": "L2", "direction": "minimize", "max_standalone_regress": 0.10},
            {"name": "PVB", "direction": "minimize", "max_standalone_regress": 0.05},
        ],
        constraints={"max_iterations": 20, "max_gpu_hours": 120, "max_single_run_hours": 12},
        stop_policy={"no_improvement_rounds": 3},
    )


def test_envelope_has_allowed_and_denied(tmp_framework):
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal())
    assert "**/dev/**" in env.allowed_paths
    assert "lithobench/**" in env.denied_paths
    assert "filesystem.read" in env.tool_permissions
    assert env.stop_after["max_iterations"] == 20
    assert env.metric_policy["primary"]["name"] == "EPE"


def test_evaluate_denied_for_immutable(tmp_framework):
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal())
    assert pe.evaluate("write", "lithobench/evaluate.py", env) == "denied"
    assert pe.evaluate("write", "config/lithosimple.txt", env) == "denied"


def test_evaluate_allowed_for_editable(tmp_framework):
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal())
    assert pe.evaluate("write", "dev/KAUNetILT.py", env) == "allowed"
    assert pe.evaluate("write", "losses/corner_loss.py", env) == "allowed"
    assert pe.evaluate("write", "configs/exp0042.yaml", env) == "allowed"


def test_evaluate_read_allowed_anywhere(tmp_framework):
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal())
    assert pe.evaluate("read", "lithobench/evaluate.py", env) == "allowed"


def test_evaluate_default_deny_unknown_write(tmp_framework):
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal())
    # 未显式放行且非不可变 → 默认拒绝
    assert pe.evaluate("write", "scripts/random_script.py", env) == "denied"


def test_human_override_beats_domain_allow(tmp_framework):
    # 人工 override 禁止一个本应 allowed 的路径
    (tmp_framework / "state" / "human_override.json").write_text(
        json.dumps({"deny_write": ["**/dev/KAUNetILT.py"]}), encoding="utf-8"
    )
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal())
    assert "**/dev/KAUNetILT.py" in env.denied_paths
    assert pe.evaluate("write", "dev/KAUNetILT.py", env) == "denied"


def test_specificity_wins_over_broader_pattern(tmp_framework):
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal())
    # 更具体的 deny (config/lithosimple.txt) 覆盖更宽泛的 allow (**/configs/** 不匹配，但用于验证优先级)
    assert pe.evaluate("write", "config/lithosimple.txt", env) == "denied"


def test_evaluate_needs_approval_for_high_risk(tmp_framework):
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal(), risk_level="L4")
    # L4 写 dev 允许目录 → needs_approval
    assert pe.evaluate("write", "dev/MorphKANILT.py", env) == "needs_approval"


def test_experiment_layer_declared_change_allowed(tmp_framework):
    # experiment 层：本轮声明的改动文件（即使不在宪法/领域 allow 宽范围内）→ allowed
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal(), changed_files=["scripts/mystery.py"])
    assert "scripts/mystery.py" in env.allowed_paths
    assert pe.evaluate("write", "scripts/mystery.py", env) == "allowed"
    # 未声明的文件不因 experiment 层放行 → 默认拒绝
    assert pe.evaluate("write", "scripts/other.py", env) == "denied"


def test_domain_frozen_path_denied(tmp_framework, tmp_path):
    # 领域冻结路径：独立策略目录验证（不影响共享 fixture 的 dev/ 断言）
    import shutil

    fw = tmp_path / "fw"
    shutil.copytree(tmp_framework, fw)
    dom = fw / "policies" / "domain" / "ai_ilt.yaml"
    dom.write_text(
        dom.read_text(encoding="utf-8") + "frozen_paths:\n  - \"**/dev/KAUNetILT.py\"\n",
        encoding="utf-8",
    )
    pe = PolicyEngine(fw)
    env = pe.load(_goal())
    # 领域冻结 beats 宪法/领域 allow：dev/KAUNetILT.py 本可写，被 frozen 拒绝
    assert "**/dev/KAUNetILT.py" in env.denied_paths
    assert pe.evaluate("write", "dev/KAUNetILT.py", env) == "denied"


def test_human_override_merged_into_constitution(tmp_framework):
    # human_override 不再独立成层，而是并入 constitution 层：仍是最强运行时修订
    import json

    (tmp_framework / "state" / "human_override.json").write_text(
        json.dumps({"deny_write": ["**/dev/KAUNetILT.py"]}), encoding="utf-8"
    )
    pe = PolicyEngine(tmp_framework)
    env = pe.load(_goal())
    assert env.source_layers == ["constitution", "domain"]  # 无独立 human_override 层
    assert pe.evaluate("write", "dev/KAUNetILT.py", env) == "denied"
