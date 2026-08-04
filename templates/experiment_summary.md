# {{ experiment_id }} <一句话标题>

- **Hypothesis**: <假设一句话>
- **Change**: <改动一句话>
- **Result**: <主/次指标变化数字>
- **Decision**: <KEEP_AS_BEST / KEEP_AS_CANDIDATE / REJECT / RUN_CONFIRMATION / ROLLBACK ...>
- **Evidence**: <1–2 条关键证据>
- **Lessons**: <可复用教训>
- **Next**: <下一轮建议>

> 200–500 字情景摘要；结构化字段在 `registry/experiments.db`（metrics/decisions）。<br>
> seed: {{ seed }}（single_seed: {{ single_seed }}）　commit: {{ commit }}　parent: {{ parent_run_id }}
