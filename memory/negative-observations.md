---
name: negative-observations
description: 失败实验的信息价值等于成功实验，REJECT也应记录到历史
metadata:
  type: project
---

**当前问题：** learn.py 只记录 KEEP_AS_BEST/KEEP_AS_CANDIDATE/RUN_CONFIRMATION，REJECT/ROLLBACK 不记录。

**为什么错误：** 失败实验提供critical negative observations：
- w_edge=8 → 17.7 (过强边缘权重有害)
- base=48 → OOM (显存上限)
- lr=1e-5 → 16.8 (S3 LR过低)
- depth=5 → 无收益
- beta=20 → 无收益
- w_field=0.5 → 14.4

这些negative observations防止系统在context压缩后重走失败路径。

**How to apply:**
- REJECT实验同样记录到experience.jsonl（标记outcome=negative）
- context_builder应包含负样本的summary（不仅仅是最近5个KEEP实验）
- HPO surrogate model需要negative observations来建立准确的p(EPE|x)

Related: [[llm-vs-hpo]], [[seed-overfitting]]
