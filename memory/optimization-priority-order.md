---
name: optimization-priority-order
description: 优化顺序：网络架构→训练方法→超参数，逐层穷尽
metadata:
  type: user
---

优化必须严格按以下顺序执行，每层穷尽后再进入下一层：
1. **网络架构优化** — 探索所有可能的架构改进（depth/base、Normalization、Activation、Attention、Kernel size 等）
2. **训练方法优化** — EMA、Cosine LR、Warmup、Gradient Accumulation 等
3. **超参数调优** — 最后才做，因为架构和方法未定时的超参无意义

**Why:** 在错误的架构上调参是浪费时间。必须先确定最优架构，再优化训练方法，最后细调超参。
**How to apply:** 每个阶段没有轮次上限，做到极致。不要因为"看起来已经很好了"就跳到下一步。
Related: [[root-cause-analysis]], [[monitoring-frequency]]
