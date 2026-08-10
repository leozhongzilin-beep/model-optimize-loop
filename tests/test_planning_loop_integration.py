import re
import sys

from orchestration.planning import (
    InitialAssessmentEngine,
    PlanRevisionEngine,
    ResearchPlanBuilder,
    StrategicReviewEngine,
)
from orchestration.registry import Registry
from orchestration.runner import Runner
from orchestration.schema import ExperimentRecord, ResearchGoal, RunSpec


class FakeLoopAdapter:
    def direction_catalog(self, goal, assessment):
        return [
            {"direction_id": "alpha", "title": "Alpha", "rationale": "first hypothesis",
             "hypothesis": "alpha improves score", "priority_score": 0.7, "iteration_budget": 4},
            {"direction_id": "beta", "title": "Beta", "rationale": "independent hypothesis",
             "hypothesis": "beta improves score", "priority_score": 0.5, "iteration_budget": 4},
        ]

    def candidate_catalog(self, direction_id, goal, assessment):
        return [
            {"candidate_id": f"{direction_id}-1", "sequence": 1,
             "experiment_type": "HYPERPARAMETER_SEARCH"},
            {"candidate_id": f"{direction_id}-2", "sequence": 2,
             "experiment_type": "HYPERPARAMETER_SEARCH"},
        ]

    def validate_plan_change(self, change):
        return True, []


def test_executable_two_stage_loop_and_plan_reorder(tmp_path):
    train_script = tmp_path / "fake_train.py"
    train_script.write_text(
        "import argparse\n"
        "p=argparse.ArgumentParser(); p.add_argument('--score', type=float); a=p.parse_args()\n"
        "print(f'score={a.score}')\n",
        encoding="utf-8",
    )
    goal = ResearchGoal(
        goal_id="fake-loop", title="fake executable loop",
        primary_metric={"name": "score", "direction": "maximize"},
        constraints={"max_iterations": 8, "max_gpu_hours": 0},
    )
    assessment = InitialAssessmentEngine().build_report(
        assessment_id="assessment-1", goal=goal, baseline_metrics={"score": 10.0}
    )
    adapter = FakeLoopAdapter()
    plan = ResearchPlanBuilder().build(
        plan_id="plan-1", goal=goal, assessment=assessment, adapter=adapter
    )
    plan.stages[0].iteration_budget = 2
    plan.stages[1].iteration_budget = 2

    registry = Registry(tmp_path / "registry")
    runner = Runner(
        python_exe=sys.executable,
        registry=registry,
        parse_metrics=lambda text: {"score": float(re.search(r"score=([\d.]+)", text).group(1))},
    )
    experiments = [
        ("exp-a1", "alpha", "alpha-1", 9.0, "REJECT"),
        ("exp-a2", "alpha", "alpha-2", 9.2, "REJECT"),
        ("exp-b1", "beta", "beta-1", 11.0, "KEEP_AS_BEST"),
        ("exp-b2", "beta", "beta-2", 11.2, "KEEP_AS_BEST"),
    ]
    for experiment_id, direction_id, candidate_id, score, decision in experiments:
        stage_id = plan.current_stage_id
        result = runner.run(RunSpec(
            experiment_id=experiment_id, workspace=str(tmp_path), entrypoint=train_script.name,
            command_args=["--score", str(score)], resource_limits={"timeout_seconds": 5},
            stdout_path=str(tmp_path / "logs" / f"{experiment_id}.out"),
            stderr_path=str(tmp_path / "logs" / f"{experiment_id}.err"),
        ))
        assert result.status == "COMPLETED"
        registry.insert_experiment(ExperimentRecord(
            experiment_id=experiment_id, goal_id=goal.goal_id, type="HYPERPARAMETER_SEARCH",
            status="COMPLETED", plan_id=plan.plan_id, plan_version=plan.version,
            stage_id=stage_id, direction_id=direction_id, candidate_id=candidate_id,
        ))
        registry.insert_metrics(experiment_id, result.metrics)
        registry.insert_decision(experiment_id, decision, "fake controlled result")
        plan = PlanRevisionEngine.record_experiment(
            plan, direction_id=direction_id, candidate_id=candidate_id,
            succeeded=decision == "KEEP_AS_BEST",
        )

    assert plan.current_stage_id == "CONFIRMATION"
    review = StrategicReviewEngine().analyze(
        review_id="review-1", trigger="FIXED_INTERVAL", goal=goal, plan=plan,
        experiments=registry.planning_experiments(plan.plan_id), baseline_metrics={"score": 10.0},
    )
    revised = PlanRevisionEngine().apply(
        plan, PlanRevisionEngine().proposal_from_review(review, proposal_id="revision-1"),
        adapter=adapter,
    )
    assert revised.version == 2
    assert revised.current_direction_id == "beta"
    assert {change["action"] for change in review.recommended_changes} == {"PAUSE", "PROMOTE"}
