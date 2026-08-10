"""Strategic research planning above the existing single-experiment loop.

The core is domain agnostic.  Domain adapters provide probes, directions and
candidate spaces; this module owns plan construction, review, revision,
selection and append-only persistence.
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import fmean
from typing import Any, Protocol

from orchestration._common import load_json, write_text_atomic
from orchestration.schema import (
    AssessmentProbe,
    AssessmentReport,
    DirectionReviewSummary,
    PlanCandidate,
    PlanRevisionProposal,
    PlanStage,
    ResearchDirection,
    ResearchGoal,
    ResearchPlan,
    ResearchState,
    StrategicReviewReport,
    utcnow_iso,
)


class DomainPlanningAdapter(Protocol):
    """Minimum planning surface implemented by a domain adapter."""

    def metric_schema(self) -> dict[str, Any]: ...

    def assessment_probes(self, goal: ResearchGoal) -> list[dict[str, Any]]: ...

    def direction_catalog(
        self, goal: ResearchGoal, assessment: AssessmentReport
    ) -> list[dict[str, Any]]: ...

    def candidate_catalog(
        self, direction_id: str, goal: ResearchGoal, assessment: AssessmentReport
    ) -> list[dict[str, Any]]: ...

    def validate_plan_change(self, change: dict[str, Any]) -> tuple[bool, list[str]]: ...


class InitialAssessmentEngine:
    def build_report(
        self,
        *,
        assessment_id: str,
        goal: ResearchGoal,
        baseline_metrics: dict[str, float],
        probe_results: dict[str, Any] | None = None,
        history: list[dict[str, Any]] | None = None,
        probes: list[AssessmentProbe] | None = None,
        baseline_experiment_id: str | None = None,
    ) -> AssessmentReport:
        probe_results = probe_results or {}
        history = history or []
        probes = probes or []
        required = [p for p in probes if p.required]
        completed = sum(1 for p in required if p.probe_id in probe_results)
        probe_coverage = completed / len(required) if required else 1.0
        evidence_quality = min(
            1.0,
            (0.4 if goal.primary_metric.name in baseline_metrics else 0.0)
            + 0.4 * probe_coverage
            + (0.2 if history else 0.0),
        )

        failure_modes = list(probe_results.get("failure_modes", []))
        opportunities = list(probe_results.get("opportunities", []))
        risks = list(probe_results.get("risks", []))
        decisions: dict[str, int] = {}
        for row in history:
            decision = str(row.get("decision") or "UNKNOWN")
            decisions[decision] = decisions.get(decision, 0) + 1

        return AssessmentReport(
            assessment_id=assessment_id,
            goal_id=goal.goal_id,
            baseline_experiment_id=baseline_experiment_id,
            baseline_metrics=baseline_metrics,
            probe_results=probe_results,
            history_summary={"experiments": len(history), "decisions": decisions},
            failure_modes=failure_modes,
            opportunities=opportunities,
            risks=risks,
            evidence_quality=round(evidence_quality, 4),
            created_at=utcnow_iso(),
        )


class ResearchPlanBuilder:
    def build(
        self,
        *,
        plan_id: str,
        goal: ResearchGoal,
        assessment: AssessmentReport,
        adapter: DomainPlanningAdapter,
    ) -> ResearchPlan:
        raw_directions = adapter.direction_catalog(goal, assessment)
        if not raw_directions:
            raise ValueError("domain adapter returned no research directions")

        directions: list[ResearchDirection] = []
        for raw in raw_directions:
            direction_id = str(raw["direction_id"])
            candidates = [
                PlanCandidate.model_validate({**candidate, "direction_id": direction_id})
                for candidate in adapter.candidate_catalog(direction_id, goal, assessment)
            ]
            directions.append(
                ResearchDirection.model_validate({**raw, "candidates": candidates})
            )

        directions.sort(key=lambda item: (-item.priority_score, item.direction_id))
        current_direction = directions[0]
        current_direction.status = "ACTIVE"
        if current_direction.candidates:
            current_direction.candidates[0].status = "READY"

        stages = self._default_stages(goal.constraints.max_iterations, directions)
        stages[0].status = "ACTIVE"
        now = utcnow_iso()
        return ResearchPlan(
            plan_id=plan_id,
            goal_id=goal.goal_id,
            version=1,
            horizon=goal.constraints.max_iterations,
            baseline_assessment_id=assessment.assessment_id,
            current_stage_id=stages[0].stage_id,
            current_direction_id=current_direction.direction_id,
            stages=stages,
            directions=directions,
            status="ACTIVE",
            created_at=now,
            updated_at=now,
        )

    @staticmethod
    def _default_stages(horizon: int, directions: list[ResearchDirection]) -> list[PlanStage]:
        calibration = max(1, horizon // 5)
        confirmation = max(1, horizon // 5)
        targeted = max(1, horizon - calibration - confirmation)
        ids = [item.direction_id for item in directions]
        return [
            PlanStage(
                stage_id="CALIBRATION", order=1,
                objective="Validate the baseline and cheaply discriminate research directions.",
                direction_ids=ids, iteration_budget=calibration,
                entry_conditions=["baseline assessment completed"],
                exit_conditions=["at least one direction has usable evidence"],
            ),
            PlanStage(
                stage_id="TARGETED_OPTIMIZATION", order=2,
                objective="Invest in the strongest evidence-backed directions.",
                direction_ids=ids, iteration_budget=targeted,
                entry_conditions=["calibration exit conditions met"],
                exit_conditions=["candidate improvement requires confirmation or budget is exhausted"],
            ),
            PlanStage(
                stage_id="CONFIRMATION", order=3,
                objective="Confirm stability and reject seed- or sample-specific gains.",
                direction_ids=ids, iteration_budget=confirmation,
                entry_conditions=["a promotable candidate exists"],
                exit_conditions=["confirmation succeeds or plan budget is exhausted"],
            ),
        ]


class StrategicReviewEngine:
    SUCCESS_DECISIONS = {"KEEP_AS_BEST", "KEEP_AS_CANDIDATE"}
    FAILURE_DECISIONS = {"REJECT", "ROLLBACK"}

    def should_review(
        self,
        state: ResearchState,
        plan: ResearchPlan,
        *,
        evidence_conflict: bool = False,
        direction_exhausted: bool = False,
        manual: bool = False,
    ) -> str | None:
        if manual:
            return "MANUAL"
        if evidence_conflict and plan.review_policy.review_on_evidence_conflict:
            return "EVIDENCE_CONFLICT"
        if direction_exhausted and plan.review_policy.review_on_direction_exhaustion:
            return "DIRECTION_EXHAUSTED"
        if state.no_improvement_rounds >= plan.review_policy.no_improvement_rounds:
            return "NO_IMPROVEMENT"
        if state.rounds_since_review >= plan.review_policy.fixed_interval_rounds:
            return "FIXED_INTERVAL"
        return None

    def analyze(
        self,
        *,
        review_id: str,
        trigger: str,
        goal: ResearchGoal,
        plan: ResearchPlan,
        experiments: list[dict[str, Any]],
        baseline_metrics: dict[str, float],
    ) -> StrategicReviewReport:
        primary = goal.primary_metric.name
        direction_summaries: list[DirectionReviewSummary] = []
        changes: list[dict[str, Any]] = []
        total_gpu = 0.0
        failure_summary: dict[str, int] = {}

        for direction in plan.directions:
            rows = [row for row in experiments if row.get("direction_id") == direction.direction_id]
            successes = sum(row.get("decision") in self.SUCCESS_DECISIONS for row in rows)
            failures = sum(row.get("decision") in self.FAILURE_DECISIONS for row in rows)
            deltas = [
                self._improvement(
                    baseline_metrics.get(primary),
                    (row.get("metrics") or {}).get(primary),
                    goal.primary_metric.direction,
                )
                for row in rows
            ]
            deltas = [value for value in deltas if value is not None]
            gpu_hours = sum(float(row.get("gpu_hours") or 0.0) for row in rows)
            total_gpu += gpu_hours
            recommendation = self._recommend(direction, len(rows), successes, failures, deltas)
            if recommendation != "KEEP":
                changes.append({"direction_id": direction.direction_id, "action": recommendation})
            for row in rows:
                failure_mode = row.get("failure_mode")
                if failure_mode:
                    failure_summary[str(failure_mode)] = failure_summary.get(str(failure_mode), 0) + 1
            direction_summaries.append(
                DirectionReviewSummary(
                    direction_id=direction.direction_id,
                    experiments=len(rows), successes=successes, failures=failures,
                    success_rate=(successes / len(rows) if rows else 0.0),
                    primary_delta_mean=(fmean(deltas) if deltas else None),
                    gpu_hours=gpu_hours, recommendation=recommendation,
                    evidence=[str(row.get("experiment_id")) for row in rows],
                )
            )

        covered = [str(row.get("experiment_id")) for row in experiments]
        directions_tried = sum(summary.experiments > 0 for summary in direction_summaries)
        local_search_risk = len(experiments) >= 3 and directions_tried <= 1
        quality = min(1.0, len(experiments) / max(1, len(plan.directions) * 2))
        high_risk = any(
            change.get("direction_id") == direction.direction_id
            and any(candidate.risk_level in {"L3", "L4", "L5"} for candidate in direction.candidates)
            for change in changes
            for direction in plan.directions
        )
        return StrategicReviewReport(
            review_id=review_id,
            plan_id=plan.plan_id,
            plan_version=plan.version,
            trigger=trigger,
            covered_experiments=covered,
            metric_summary={"primary_metric": primary, "baseline": baseline_metrics.get(primary)},
            direction_summaries=direction_summaries,
            failure_summary=failure_summary,
            budget_summary={
                "iterations_used": float(len(experiments)),
                "iteration_budget": float(plan.horizon),
                "gpu_hours": total_gpu,
            },
            evidence_quality=round(quality, 4),
            plan_health={
                "directions_tried": directions_tried,
                "local_search_risk": local_search_risk,
                "budget_fraction": len(experiments) / plan.horizon,
            },
            recommended_changes=changes,
            confidence=round(quality, 4),
            approval_required=high_risk,
            created_at=utcnow_iso(),
        )

    @staticmethod
    def _improvement(baseline: float | None, result: float | None, direction: str) -> float | None:
        if baseline is None or result is None:
            return None
        scale = abs(baseline) or 1.0
        return ((baseline - result) if direction == "minimize" else (result - baseline)) / scale

    @staticmethod
    def _recommend(
        direction: ResearchDirection,
        experiments: int,
        successes: int,
        failures: int,
        deltas: list[float],
    ) -> str:
        mean_delta = fmean(deltas) if deltas else None
        if experiments >= 2 and successes == 0 and failures >= 2:
            return "PAUSE"
        if experiments >= 2 and successes / experiments >= 0.5 and (mean_delta or 0.0) > 0:
            return "PROMOTE"
        if experiments >= 2 and (mean_delta or 0.0) <= 0:
            return "DEPRIORITIZE"
        if direction.iterations_spent >= direction.iteration_budget or experiments >= direction.iteration_budget:
            return "EXHAUST"
        return "KEEP"


class PlanRevisionEngine:
    _HIGH_RISK_SCOPES = {"DIRECTION_PORTFOLIO", "GOAL_OR_CONTRACT", "BUDGET_EXPANSION"}

    def proposal_from_review(
        self, review: StrategicReviewReport, *, proposal_id: str
    ) -> PlanRevisionProposal:
        return PlanRevisionProposal(
            proposal_id=proposal_id,
            plan_id=review.plan_id,
            from_version=review.plan_version,
            evidence_refs=[review.review_id, *review.covered_experiments],
            direction_changes=review.recommended_changes,
            rationale=f"Strategic review {review.review_id}: {review.trigger}",
            change_scope="DIRECTION_INTERNAL",
            approval_required=review.approval_required,
            created_at=utcnow_iso(),
        )

    def validate(
        self,
        plan: ResearchPlan,
        proposal: PlanRevisionProposal,
        adapter: DomainPlanningAdapter | None = None,
    ) -> tuple[bool, list[str], bool]:
        errors: list[str] = []
        if proposal.plan_id != plan.plan_id:
            errors.append("proposal plan_id does not match active plan")
        if proposal.from_version != plan.version:
            errors.append("proposal is based on a stale plan version")
        known = {direction.direction_id for direction in plan.directions}
        for change in proposal.direction_changes:
            if change.get("direction_id") not in known:
                errors.append(f"unknown direction: {change.get('direction_id')}")
            if adapter is not None:
                ok, adapter_errors = adapter.validate_plan_change(change)
                if not ok:
                    errors.extend(adapter_errors)
        requires_approval = (
            proposal.approval_required
            or proposal.change_scope in self._HIGH_RISK_SCOPES
            or any(change.get("action") in {"ADD", "REMOVE"} for change in proposal.direction_changes)
        )
        return (not errors, errors, requires_approval)

    def apply(
        self,
        plan: ResearchPlan,
        proposal: PlanRevisionProposal,
        *,
        adapter: DomainPlanningAdapter | None = None,
        approved: bool = False,
    ) -> ResearchPlan:
        ok, errors, requires_approval = self.validate(plan, proposal, adapter)
        if not ok:
            raise ValueError("invalid plan revision: " + "; ".join(errors))
        if requires_approval and not approved:
            waiting = ResearchPlan.model_validate(plan.model_dump(mode="json"))
            waiting.status = "WAITING_APPROVAL"
            waiting.updated_at = utcnow_iso()
            return waiting

        data = plan.model_dump(mode="json")
        by_id = {item["direction_id"]: item for item in data["directions"]}
        for change in proposal.direction_changes:
            direction = by_id[change["direction_id"]]
            action = change.get("action")
            if action == "PROMOTE":
                direction["priority_score"] = min(1.0, direction["priority_score"] + 0.15)
            elif action == "DEPRIORITIZE":
                direction["priority_score"] = max(0.0, direction["priority_score"] - 0.15)
            elif action == "PAUSE":
                direction["status"] = "PAUSED"
            elif action == "EXHAUST":
                direction["status"] = "EXHAUSTED"
            elif action == "CONFIRM":
                direction["status"] = "CONFIRMING"
            if "priority_score" in change:
                direction["priority_score"] = change["priority_score"]
            if "status" in change:
                direction["status"] = change["status"]

        data["parent_version"] = plan.version
        data["version"] = plan.version + 1
        data["status"] = "ACTIVE"
        data["updated_at"] = utcnow_iso()
        active = [item for item in data["directions"] if item["status"] not in {"PAUSED", "EXHAUSTED", "COMPLETED"}]
        if active:
            active.sort(key=lambda item: (-item["priority_score"], item["direction_id"]))
            data["current_direction_id"] = active[0]["direction_id"]
        return ResearchPlan.model_validate(data)

    @staticmethod
    def select_next_candidate(plan: ResearchPlan) -> PlanCandidate | None:
        stage = next((item for item in plan.stages if item.stage_id == plan.current_stage_id), None)
        allowed = set(stage.direction_ids) if stage else {item.direction_id for item in plan.directions}
        directions = [
            item for item in plan.directions
            if item.direction_id in allowed and item.status not in {"PAUSED", "EXHAUSTED", "COMPLETED"}
        ]
        directions.sort(key=lambda item: (-item.priority_score, item.direction_id))
        for direction in directions:
            if any(
                dependency.status != "COMPLETED"
                for dependency in plan.directions
                if dependency.direction_id in direction.dependencies
            ):
                continue
            ready = [item for item in direction.candidates if item.status in {"READY", "PLANNED"}]
            ready.sort(key=lambda item: (item.sequence, item.candidate_id))
            if ready:
                return ready[0]
        return None

    @staticmethod
    def record_experiment(
        plan: ResearchPlan, *, direction_id: str, candidate_id: str, succeeded: bool
    ) -> ResearchPlan:
        """Account for one round and deterministically advance exhausted stages."""
        data = plan.model_dump(mode="json")
        direction = next((d for d in data["directions"] if d["direction_id"] == direction_id), None)
        if direction is None:
            raise ValueError(f"unknown direction: {direction_id}")
        candidate = next((c for c in direction["candidates"] if c["candidate_id"] == candidate_id), None)
        if candidate is None:
            raise ValueError(f"unknown candidate: {candidate_id}")
        candidate["status"] = "COMPLETED" if succeeded else "REJECTED"
        direction["iterations_spent"] += 1
        if direction["iterations_spent"] >= direction["iteration_budget"]:
            direction["status"] = "EXHAUSTED"

        stage = next((s for s in data["stages"] if s["stage_id"] == data["current_stage_id"]), None)
        if stage is not None:
            stage["iterations_spent"] += 1
            if stage["iterations_spent"] >= stage["iteration_budget"]:
                stage["status"] = "COMPLETED"
                following = sorted(
                    (s for s in data["stages"] if s["order"] > stage["order"]),
                    key=lambda s: s["order"],
                )
                if following:
                    following[0]["status"] = "ACTIVE"
                    data["current_stage_id"] = following[0]["stage_id"]
                else:
                    data["status"] = "COMPLETED"
        data["updated_at"] = utcnow_iso()
        return ResearchPlan.model_validate(data)


class PlanStore:
    """Atomic current state plus immutable versioned planning artifacts."""

    def __init__(self, framework_root: str | Path):
        self.root = Path(framework_root)
        self.state = self.root / "state"
        self.current_plan = self.state / "research_plan.json"
        self.plan_versions = self.state / "plan_versions"
        self.assessments = self.state / "assessments"
        self.reviews = self.state / "strategic_reviews"

    def save_assessment(self, report: AssessmentReport) -> Path:
        path = self.assessments / f"{report.assessment_id}.json"
        self._write_model(path, report.model_dump(mode="json"))
        return path

    def save_plan(self, plan: ResearchPlan) -> tuple[Path, Path]:
        version_path = self.plan_versions / f"{plan.plan_id}-v{plan.version}.json"
        if version_path.exists():
            existing = ResearchPlan.model_validate(load_json(version_path))
            if existing.model_dump(mode="json") != plan.model_dump(mode="json"):
                raise ValueError(f"plan version already exists with different content: {version_path}")
        else:
            self._write_model(version_path, plan.model_dump(mode="json"))
        self._write_model(self.current_plan, plan.model_dump(mode="json"))
        return self.current_plan, version_path

    def load_plan(self) -> ResearchPlan | None:
        if not self.current_plan.exists():
            return None
        return ResearchPlan.model_validate(load_json(self.current_plan))

    def save_review(self, report: StrategicReviewReport) -> Path:
        path = self.reviews / f"{report.review_id}.json"
        self._write_model(path, report.model_dump(mode="json"))
        return path

    def save_revision(self, proposal: PlanRevisionProposal, status: str = "PROPOSED", to_version: int | None = None) -> Path:
        path = self.state / "plan_versions" / f"{proposal.proposal_id}.revision.json"
        payload = proposal.model_dump(mode="json")
        payload["status"] = status
        payload["to_version"] = to_version
        self._write_model(path, payload)
        return path

    @staticmethod
    def _write_model(path: Path, payload: dict[str, Any]) -> None:
        write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


__all__ = [
    "DomainPlanningAdapter",
    "InitialAssessmentEngine",
    "ResearchPlanBuilder",
    "StrategicReviewEngine",
    "PlanRevisionEngine",
    "PlanStore",
]
