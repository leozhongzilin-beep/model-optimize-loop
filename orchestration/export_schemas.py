"""导出 Pydantic 模型为 schemas/*.schema.json（幂等，保证 schema 与模型一致）。

用法: python -m orchestration.export_schemas
"""

from __future__ import annotations

import json
from pathlib import Path

from orchestration.schema import (
    Candidate,
    Decision,
    Diagnosis,
    ExperimentPlan,
    ExperimentRecord,
    AssessmentReport,
    PlanRevisionProposal,
    ResearchPlan,
    ResearchGoal,
    ResearchState,
    StrategicReviewReport,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "schemas"

MAPPING = {
    "research_goal": ResearchGoal,
    "candidate": Candidate,
    "experiment_plan": ExperimentPlan,
    "experiment_record": ExperimentRecord,
    "diagnosis": Diagnosis,
    "decision": Decision,
    "research_state": ResearchState,
    "assessment_report": AssessmentReport,
    "research_plan": ResearchPlan,
    "strategic_review": StrategicReviewReport,
    "plan_revision": PlanRevisionProposal,
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, model in MAPPING.items():
        schema = model.model_json_schema()
        schema["title"] = f"{name} (model-optimize-loop)"
        path = OUT / f"{name}.schema.json"
        path.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {path.name}")


if __name__ == "__main__":
    main()
