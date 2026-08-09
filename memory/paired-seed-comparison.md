---
name: paired-seed-comparison
description: 用paired-seed差值比较candidate，非独立均值比较
metadata:
  type: project
---

**为什么paired-seed更好：**

Candidate A: [seed2026→5.3, 2025→5.9, 1234→5.7] mean=5.63
Incumbent B: [seed2026→5.6, 2025→6.1, 1234→5.8] mean=5.83

不要只比较mean(A)<mean(B)。

**正确方法：** 计算每个seed的paired difference：
- Δ_2026 = 5.3-5.6 = -0.3
- Δ_2025 = 5.9-6.1 = -0.2
- Δ_1234 = 5.7-5.8 = -0.1

这比独立均值比较更有意义，因为抵消了seed随机难度。

**How to apply:**
- Confirmation gate必须用paired-seed comparison
- 同一seed跑incumbent和candidate，计算per-seed Δ
- 统计检验(如paired t-test)判断显著性

Related: [[seed-overfitting]], [[multi-seed-confirmation]]
