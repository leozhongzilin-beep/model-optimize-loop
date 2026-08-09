---
name: root-cause-analysis
description: 分析失败根因而非盲调参数
metadata:
  type: user
---

每次实验失败后，必须分析底层原因，而不是只记录"不好就换下一个"。

**实例：** epoch=12 比 epoch=8 差→应分析 S3/(S1+S2) 比例变化→S3 占比从 25%→19%→17%，说明 S3 相对不足→验证 S3 LR 提升→EPE 从 12.7 降到 4.9。

**Why:** 盲调参数浪费时间（前 11 轮全败）。分析根因后才找到 S3 LR 这个真正驱动因素。
**How to apply:** 每次结果出来后问三个问题：1) 为什么变好/变差？2) 底层机制是什么？3) 下一步如何针对性改进？
Related: [[optimization-priority-order]], [[experiment-log-pattern]]
