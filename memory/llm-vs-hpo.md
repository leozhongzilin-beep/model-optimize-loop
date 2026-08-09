---
name: llm-vs-hpo
description: LLM决定"搜什么"，数值优化器(TPE/BO)决定"搜多少"
metadata:
  type: project
---

**核心架构缺陷：** 当前loop用LLM同时决定研究方向和具体数值，这本质是intelligent coordinate descent，不是现代HPO。

**正确分层：**
- LLM (Research Agent): 诊断瓶颈、选择实验family、设计新loss/architecture、提出可证伪假设
- HPO Engine (数值优化器): TPE/BO/CMA-ES 搜索LR、权重、epochs等连续参数的具体值

**数值优化器优势：**
- 从全历史experiment table建 p(EPE|x) surrogate model
- 自动处理参数交互（如LR×w_pvb相关）
- REJECT实验同样提供有价值的negative observations
- 比LLM逐个挑数值高效得多

**推荐实现：** TPE + successive confirmation (对单次训练成本高的场景最优)

Related: [[seed-overfitting]], [[negative-observations]]
