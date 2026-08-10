# Memory Index

## 用户规则
- [优化顺序：架构→训练→调参](memory/optimization-priority-order.md) — 严格分层优化，每层穷尽
- [根因分析而非盲调参数](memory/root-cause-analysis.md) — 分析底层机制
- [训练监控频率](memory/monitoring-frequency.md) — 每2分钟检查GPU和训练状态

## 项目规则（评审驱动）
- [Seed过拟合](memory/seed-overfitting.md) — 固定seed做adaptive search的统计陷阱
- [LLM vs HPO分工](memory/llm-vs-hpo.md) — LLM决定搜什么，数值优化器决定搜多少
- [失败实验也是信息](memory/negative-observations.md) — REJECT实验=negative evidence
- [Paired-seed比较](memory/paired-seed-comparison.md) — per-seed差值而非独立均值

## 系统模块（Phase System）
- `orchestration/phase_manager.py` — Global Research Phase State Machine
- `orchestration/search_table.py` — 结构化实验特征表
- `orchestration/hpo_adapter.py` — 可插拔 HPO backend
- `state/research_plan.yaml` — 六阶段研究计划 (P0-P5)
- `state/migration_report.md` — 历史实验迁移报告
