from __future__ import annotations

import pytest

from orchestration.planning import (
    InitialAssessmentEngine,
    PlanRevisionEngine,
    PlanStore,
    ResearchPlanBuilder,
    StrategicReviewEngine,
)
from orchestration.schema import AssessmentProbe, PlanRevisionProposal, ResearchGoal, ResearchState


class FakeAdapter:
    def metric_schema(self):
        return {"primary": {"name": "score", "direction": "maximize"}}

    def assessment_probes(self, goal):
        return [{"probe_id": "distribution", "title": "distribution", "kind": "ERROR_DISTRIBUTION"}]

    def direction_catalog(self, goal, assessment):
        return [
            {"direction_id": "alpha", "title": "Alpha", "rationale": "cheap", "hypothesis": "A",
             "priority_score": 0.7, "iteration_budget": 2},
            {"direction_id": "beta", "title": "Beta", "rationale": "independent", "hypothesis": "B",
             "priority_score": 0.5, "iteration_budget": 2},
        ]

    def candidate_catalog(self, direction_id, goal, assessment):
        return [{"candidate_id": f"{direction_id}-1", "sequence": 1,
                 "experiment_type": "HYPERPARAMETER_SEARCH", "changes": {"x": 1}}]

    def validate_plan_change(self, change):
        return (change.get("action") != "ILLEGAL", ["illegal action"] if change.get("action") == "ILLEGAL" else [])


@pytest.fixture
def goal():
    return ResearchGoal(
        goal_id="g1", title="maximize score",
        primary_metric={"name": "score", "direction": "maximize", "min_improvement": 0.02},
        constraints={"max_iterations": 10, "max_gpu_hours": 10},
    )


@pytest.fixture
def artifacts(goal):
    adapter = FakeAdapter()
    probes = [AssessmentProbe.model_validate(p) for p in adapter.assessment_probes(goal)]
    assessment = InitialAssessmentEngine().build_report(
        assessment_id="a1", goal=goal, baseline_metrics={"score": 10.0},
        probe_results={"distribution": {"p90": 2.0}}, probes=probes,
    )
    plan = ResearchPlanBuilder().build(plan_id="p1", goal=goal, assessment=assessment, adapter=adapter)
    return adapter, assessment, plan


def test_initial_assessment_generates_multistage_plan(artifacts):
    _, assessment, plan = artifacts
    assert assessment.evidence_quality == 0.8
    assert [s.stage_id for s in plan.stages] == ["CALIBRATION", "TARGETED_OPTIMIZATION", "CONFIRMATION"]
    assert plan.version == 1 and plan.current_direction_id == "alpha"


def test_fixed_and_early_review_triggers(artifacts):
    _, _, plan = artifacts
    engine = StrategicReviewEngine()
    assert engine.should_review(ResearchState(goal_id="g1", rounds_since_review=4), plan) == "FIXED_INTERVAL"
    assert engine.should_review(ResearchState(goal_id="g1", no_improvement_rounds=2), plan) == "NO_IMPROVEMENT"


def test_review_promotes_success_and_pauses_repeated_failure(goal, artifacts):
    _, _, plan = artifacts
    rows = [
        {"experiment_id": "a1", "direction_id": "alpha", "decision": "KEEP_AS_BEST", "metrics": {"score": 11.0}},
        {"experiment_id": "a2", "direction_id": "alpha", "decision": "KEEP_AS_CANDIDATE", "metrics": {"score": 10.5}},
        {"experiment_id": "b1", "direction_id": "beta", "decision": "REJECT", "metrics": {"score": 9.9}},
        {"experiment_id": "b2", "direction_id": "beta", "decision": "ROLLBACK", "metrics": {"score": 9.8}},
    ]
    review = StrategicReviewEngine().analyze(
        review_id="r1", trigger="FIXED_INTERVAL", goal=goal, plan=plan,
        experiments=rows, baseline_metrics={"score": 10.0},
    )
    assert {c["direction_id"]: c["action"] for c in review.recommended_changes} == {"alpha": "PROMOTE", "beta": "PAUSE"}
    revised = PlanRevisionEngine().apply(plan, PlanRevisionEngine().proposal_from_review(review, proposal_id="pr1"), adapter=FakeAdapter())
    by_id = {d.direction_id: d for d in revised.directions}
    assert revised.version == 2 and by_id["alpha"].priority_score > 0.7 and by_id["beta"].status == "PAUSED"


def test_budget_exhaustion_and_stage_progression(artifacts):
    _, _, plan = artifacts
    plan.stages[0].iteration_budget = 1
    updated = PlanRevisionEngine.record_experiment(plan, direction_id="alpha", candidate_id="alpha-1", succeeded=True)
    assert updated.current_stage_id == "TARGETED_OPTIMIZATION"
    updated.directions[0].iterations_spent = updated.directions[0].iteration_budget
    review = StrategicReviewEngine().analyze(
        review_id="r2", trigger="DIRECTION_EXHAUSTED", goal=ResearchGoal(
            goal_id="g1", title="x", primary_metric={"name": "score", "direction": "maximize"}
        ), plan=updated, experiments=[], baseline_metrics={"score": 10.0},
    )
    assert any(c == {"direction_id": "alpha", "action": "EXHAUST"} for c in review.recommended_changes)


def test_revision_validation_and_high_risk_approval(artifacts):
    adapter, _, plan = artifacts
    illegal = PlanRevisionProposal(
        proposal_id="bad", plan_id="p1", from_version=1, rationale="bad",
        direction_changes=[{"direction_id": "missing", "action": "PROMOTE"}],
    )
    with pytest.raises(ValueError, match="unknown direction"):
        PlanRevisionEngine().apply(plan, illegal, adapter=adapter)
    risky = PlanRevisionProposal(
        proposal_id="risk", plan_id="p1", from_version=1, rationale="portfolio change",
        change_scope="DIRECTION_PORTFOLIO", direction_changes=[{"direction_id": "alpha", "action": "PROMOTE"}],
    )
    waiting = PlanRevisionEngine().apply(plan, risky, adapter=adapter)
    assert waiting.status == "WAITING_APPROVAL" and waiting.version == 1
    approved = PlanRevisionEngine().apply(plan, risky, adapter=adapter, approved=True)
    assert approved.version == 2 and approved.status == "ACTIVE"


def test_old_state_migrates_and_plan_store_is_append_only(tmp_path, artifacts):
    _, assessment, plan = artifacts
    old = ResearchState.model_validate({"goal_id": "g1", "iterations_used": 3})
    assert old.plan_version is None and old.rounds_since_review == 0
    store = PlanStore(tmp_path)
    store.save_assessment(assessment)
    _, version = store.save_plan(plan)
    assert version.exists() and store.load_plan().version == 1
    changed = plan.model_copy(deep=True)
    changed.status = "PAUSED"
    with pytest.raises(ValueError, match="already exists"):
        store.save_plan(changed)


def test_fake_two_stage_loop_reorders_plan(goal, artifacts):
    _, _, plan = artifacts
    plan.stages[0].iteration_budget = 1
    plan.stages[1].iteration_budget = 1
    after_first = PlanRevisionEngine.record_experiment(plan, direction_id="alpha", candidate_id="alpha-1", succeeded=False)
    assert after_first.current_stage_id == "TARGETED_OPTIMIZATION"
    review = StrategicReviewEngine().analyze(
        review_id="reorder", trigger="MANUAL", goal=goal, plan=after_first,
        experiments=[
            {"experiment_id": "a1", "direction_id": "alpha", "decision": "REJECT", "metrics": {"score": 9.0}},
            {"experiment_id": "a2", "direction_id": "alpha", "decision": "REJECT", "metrics": {"score": 9.2}},
            {"experiment_id": "b1", "direction_id": "beta", "decision": "KEEP_AS_BEST", "metrics": {"score": 11.0}},
            {"experiment_id": "b2", "direction_id": "beta", "decision": "KEEP_AS_BEST", "metrics": {"score": 11.2}},
        ], baseline_metrics={"score": 10.0},
    )
    revised = PlanRevisionEngine().apply(after_first, PlanRevisionEngine().proposal_from_review(review, proposal_id="p2"), adapter=FakeAdapter())
    assert revised.current_direction_id == "beta"
