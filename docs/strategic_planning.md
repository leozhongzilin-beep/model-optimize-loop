# Strategic Planning Layer

The planning layer is domain agnostic. A domain adapter supplies metric definitions,
assessment probes, direction templates, candidate spaces, and plan-change validation.
The core owns assessment aggregation, stage scheduling, review triggers, statistics,
budget accounting, revision validation, approval routing, and append-only persistence.

## Read-only dry run

From the repository root, prepare a JSON file containing existing baseline metrics:

```powershell
python -m orchestration.readonly_planning --baseline-json .\baseline_metrics.json
```

Optional probe results can be supplied with `--probe-results-json`. This command reads
the existing registry and state, writes only planning artifacts under `state/`, and never
calls a training entrypoint. The domain repository defaults to the relative path in
`domain_adapters/ai_ilt/policy.yaml`. For local development, set the untracked
`AI_ILT_REPO_ROOT` environment variable to the absolute repository path.

Generated artifacts:

- `state/assessments/`: baseline assessment reports
- `state/research_plan.json`: active plan
- `state/plan_versions/`: immutable plan and revision history
- `state/strategic_reviews/`: review reports

Plan revisions within a direction are automatic. Adding/removing directions, changing
the goal or evaluation contract, expanding the budget, and L3+ direction changes require
approval. Existing single-round decision, diagnosis, rollback, registry, and memory
flows remain available.
