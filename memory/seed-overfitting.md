---
name: seed-overfitting
description: 固定seed做几十轮adaptive search = 对seed过拟合
metadata:
  type: project
---

**核心问题：** 46轮实验在seed=2026上进行，EXP-034的EPE=4.9是多seed中lucky realization。

多seed数据：
- S3 LR=2e-4: seed 2026→4.9, 2025→6.1, 1234→5.9, 42→5.9
- 均值5.7，中位数5.9，seed间波动1.2 EPE

**不能宣称"2e-4是峰值"**，因为1.5e-4(5.6)和3e-4(5.2)与2e-4的差距(0.3-0.7)小于seed方差(1.2)。

正确表述：S3 LR在1.5e-4~3e-4是高质量区域，2e-4在seed=2026取得最优。

**How to apply:**
1. Best必须经过multi-seed confirmation，不论实验类型
2. 比较candidate时用paired-seed差值，不是独立均值比较
3. 报告多seed均值±std，不是单seed最优值

Related: [[multi-seed-confirmation]], [[paired-seed-comparison]]
