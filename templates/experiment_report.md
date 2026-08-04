# Experiment {{ experiment_id }}

> 生成时间：{{ generated_at }}　goal：{{ goal_id }}

## Goal
{{ goal.title }} — 主指标 {{ goal.primary_metric.name }}({{ goal.primary_metric.direction }}),
target={{ goal.primary_metric.target }}

## Parent Run
{{ parent_run_id | default("无") }}

## Observation
{{ observation }}

## Diagnosis
{{ diagnosis }}（证据：{{ diagnosis_evidence }}）

## Hypothesis
{{ hypothesis }}
- expected_outcome: {{ expected_outcome }}
- falsification_condition: {{ falsification_condition }}

## Code Changes
{% for f in changed_files %}- `{{ f }}`{% endfor %}
- changes: {{ changes }}

## Configuration
```json
{{ config | tojson(indent=2) }}
```

## Constitution Manifest
```json
{{ constitution_manifest | tojson(indent=2) }}
```

## Training Summary
- command: `{{ training_command }}`
- duration_s: {{ runtime_s }}
- status: {{ run_status }}
- error_category: {{ error_category | default("—") }}

## Evaluation Results
| metric | value |
|---|---|
{% for k, v in metrics.items() %}| {{ k }} | {{ v }} |
{% endfor %}

## Comparison
- vs baseline (`{{ baseline_run }}`): {{ baseline_metrics }}
- vs best (`{{ best_run }}`): {{ best_metrics }}

## Error Analysis
- worst-case samples: {{ worst_cases }}
- pattern groups: {{ pattern_groups }}

## Resource Usage
- gpu_hours: {{ gpu_hours }}　peak_memory_gb: {{ peak_memory_gb }}

## Reviewer Result
{{ review_result }}

## Decision
**{{ decision }}** — {{ reason }}
- hypothesis_outcome: {{ hypothesis_outcome }}
- evidence: {{ evidence }}

## Lessons Learned
{{ lessons }}

## Next Action
{{ next_action }}

## Reproduction Command
```bash
# 训练
{{ reproduction_train }}
# 评测
{{ reproduction_test }}
```
- commit: {{ commit }}　seed: {{ seed }}

## Artifacts
{% for a in artifacts %}- `{{ a.type }}`: {{ a.uri }} (sha256 {{ a.sha256[:12] }}…)
{% endfor %}
