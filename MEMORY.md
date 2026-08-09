# Memory Index

- [优化顺序：架构→训练→调参](memory/optimization-priority-order.md) — 严格分层优化
- [根因分析而非盲调参数](memory/root-cause-analysis.md) — 分析底层机制而非数值对比
- [训练监控频率](memory/monitoring-frequency.md) — 每2分钟检查GPU和训练状态
- [Seed过拟合](memory/seed-overfitting.md) — 固定seed做adaptive search的统计陷阱
- [LLM vs HPO分工](memory/llm-vs-hpo.md) — LLM决定搜什么，数值优化器决定搜多少
- [失败实验也是信息](memory/negative-observations.md) — REJECT实验对HPO surrogate model同样有价值
- [Paired-seed比较](memory/paired-seed-comparison.md) — 用per-seed差值而非独立均值比较candidate
