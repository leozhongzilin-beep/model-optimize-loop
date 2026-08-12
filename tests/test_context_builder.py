"""M9 context_builder 测试 (PRD §6 M9)。"""

from orchestration.context_builder import ContextBuilder
from orchestration.schema import BestRun, ResearchGoal, ResearchState


def _goal() -> ResearchGoal:
    return ResearchGoal(
        goal_id="GOAL-ILT-001",
        title="降低 EPE",
        domain="ai_ilt",
        primary_metric={"name": "EPE", "direction": "minimize", "target": 5.0},
        secondary_metrics=[{"name": "L2", "max_standalone_regress": 0.10}],
    )


def _state() -> ResearchState:
    return ResearchState(
        goal_id="GOAL-ILT-001",
        best_run=BestRun(experiment_id="EXP-0042", metrics={"EPE": 5.1}, commit="abc123"),
        baseline_run="EXP-0001",
        iterations_used=4,
        gpu_hours_used=3.5,
    )


def _exps(n: int) -> list[dict]:
    return [
        {"experiment_id": f"EXP-{i:04d}", "type": "LOSS_CHANGE", "status": "COMPLETED", "commit": f"c{i}"}
        for i in range(1, n + 1)
    ]


def test_bundle_contains_minimal_fields(tmp_framework):
    cb = ContextBuilder(tmp_framework)
    md = cb.build(goal=_goal(), state=_state(), recent_experiments=_exps(3), relevant_memory=[("exp-1", "corner loss 有效")])
    assert "GOAL-ILT-001" in md
    assert "EXP-0042" in md
    assert "EPE" in md
    assert "Constitution" in md
    assert "EXP-0001" in md  # baseline
    assert "corner loss 有效" in md


def test_bundle_embeds_envelope_and_single_entry(tmp_framework):
    cb = ContextBuilder(tmp_framework)
    md = cb.build(goal=_goal(), state=_state(), recent_experiments=_exps(2))
    # 生效 Envelope 内嵌（不再要求逐文件读 policy）
    assert "生效 Envelope" in md
    assert "allowed_paths" in md
    assert "denied_paths" in md
    assert "tool_permissions" in md
    # 本轮到读 = 唯一入口（不再列多文件必读清单）
    assert "本 bundle = **唯一入口**" in md
    assert "constitution/constitution.md（全量）" not in md
    assert "policies/global_policy.yaml + domain/goal policy" not in md


def test_bundle_caps_recent_experiments(tmp_framework):
    cb = ContextBuilder(tmp_framework)
    md = cb.build(goal=_goal(), state=_state(), recent_experiments=_exps(8))
    # 只含最近 5 个，不含第 6+ 个
    assert "EXP-0004" in md
    assert "EXP-0005" in md
    assert "EXP-0006" not in md
    assert "EXP-0007" not in md


def test_bundle_caps_relevant_memory(tmp_framework):
    cb = ContextBuilder(tmp_framework)
    memory = [(f"mem-{i}", "x" * 50) for i in range(6)]
    md = cb.build(goal=_goal(), state=_state(), relevant_memory=memory)
    # 只含前 3 条
    assert "mem-0" in md
    assert "mem-2" in md
    assert "mem-3" not in md


def test_bundle_does_not_contain_full_history(tmp_framework):
    cb = ContextBuilder(tmp_framework)
    md = cb.build(goal=_goal(), state=_state(), recent_experiments=_exps(5))
    # 不含 6 条历史
    assert md.count("## ") < 12  # M7: added Diagnostic Context section
    assert "EXP-0006" not in md


def test_write_bundle(tmp_framework):
    cb = ContextBuilder(tmp_framework)
    md = cb.build(goal=_goal(), state=_state())
    path = cb.write_bundle(md)
    assert path.endswith("context_bundle.md")
    assert (tmp_framework / "state" / "context_bundle.md").exists()


def test_bundle_injects_experiences_and_blacklist(tmp_framework):
    cb = ContextBuilder(tmp_framework)
    state = ResearchState(
        goal_id="GOAL-ILT-001",
        blacklist=["corner loss"],
    )
    md = cb.build(
        goal=_goal(),
        state=state,
        experiences=[
            {
                "change_type": "LOSS_CHANGE",
                "confirmed": True,
                "seed_controlled": False,
                "outcome": "positive",
                "delta_rel": -0.06,
                "match_score": 0.5,
                "diagnosis": "corner EPE 高",
            }
        ],
    )
    assert "历史经验" in md
    assert "LOSS_CHANGE" in md
    assert "corner loss" in md  # 黑名单渲染
    assert "match=0.50" in md
