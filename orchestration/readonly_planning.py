"""Build planning artifacts from existing results without launching training."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from domain_adapters.ai_ilt.adapter import AIILTAdapter
from orchestration._common import load_json
from orchestration.planning import (
    InitialAssessmentEngine,
    PlanStore,
    ResearchPlanBuilder,
    StrategicReviewEngine,
)
from orchestration.registry import Registry
from orchestration.schema import AssessmentProbe, ResearchGoal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only-domain strategic planning dry run")
    parser.add_argument("--framework-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--baseline-json", required=True, help="Existing baseline metrics JSON")
    parser.add_argument("--probe-results-json", default=None)
    args = parser.parse_args(argv)

    root = Path(args.framework_root).resolve()
    goal = ResearchGoal.model_validate(load_json(root / "state" / "research_goal.json"))
    baseline = json.loads(Path(args.baseline_json).read_text(encoding="utf-8"))
    probes = json.loads(Path(args.probe_results_json).read_text(encoding="utf-8")) if args.probe_results_json else {}
    adapter = AIILTAdapter(root)
    registry = Registry(root / "registry")
    history = registry.recent_experiments(100)
    assessment = InitialAssessmentEngine().build_report(
        assessment_id="assessment-readonly-v1", goal=goal, baseline_metrics=baseline,
        probe_results=probes, history=history,
        probes=[AssessmentProbe.model_validate(p) for p in adapter.assessment_probes(goal)],
    )
    plan = ResearchPlanBuilder().build(plan_id="research-plan-v1", goal=goal, assessment=assessment, adapter=adapter)
    store = PlanStore(root)
    store.save_assessment(assessment)
    store.save_plan(plan)
    experiments = registry.planning_experiments(plan.plan_id)
    review = StrategicReviewEngine().analyze(
        review_id="review-readonly-v1", trigger="MANUAL", goal=goal, plan=plan,
        experiments=experiments, baseline_metrics=baseline,
    )
    store.save_review(review)
    print(json.dumps({"assessment": assessment.assessment_id, "plan": plan.plan_id, "review": review.review_id}, ensure_ascii=False))
    print("No training command was executed; the domain repository was read-only.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
