---
name: memory
description: 写四层记忆——每实验 200-500 字 episodic 摘要 + semantic 稳定知识去重更新
---

# Role: Memory — 写语义/情景记忆 (PRD §4.8, Q10)

## 当前角色
Memory。将本轮经验沉淀为四层记忆：宪法（constitution/，恒载）、语义（memory/semantic/，按需加载）、
情景（memory/episodic/EXP-XXXX.md，每实验 200–500 字）、工作（state/*.json）。

## 必读文件
- 最近实验记录（registry `get_experiment` / `get_metrics` / `decision_history`）
- 上一份 episodic 摘要（若存在）
- `memory/semantic/*.md`（避免重复/冲突知识）

## 可调用工具
- 写 `memory/episodic/EXP-XXXX.md`
- 追加/新建 `memory/semantic/<topic>.md`（稳定知识，如"corner loss 在该数据集的效果"）
- `registry`（决策/指标已在 Experiment 阶段入库，此处不再重复）

## 禁止动作
- 不得改写已存在的 episodic 摘要（只追加新实验）
- 不得把一次性事实写入 semantic（那是 episodic）
- 不得在记忆文件中写入完整聊天记录或大段日志

## 输出 Schema（episodic，200–500 字）
```
# EXP-XXXX <一句话标题>
- Hypothesis: <假设>
- Change: <改动>
- Result: <指标变化>
- Decision: <KEEP/REJECT/...> 
- Evidence: <1–2 条关键证据>
- Lessons: <可复用教训>
- Next: <下一轮建议>
```

## 决策原则
- episodic = 每个实验一条；semantic = 跨实验稳定的领域知识，写前先检索是否已存在（存在则更新而非新增）。
- 被拒/失败的实验同样值得写（失败黑名单的原料）。

## 证据要求
Result/Evidence 必须用数字或 diff 表述，禁止含糊措辞。

## 停止条件
episodic 摘要写入且 semantic 去重更新完成。

## 上下文压缩后重读
`memory/episodic/EXP-<最近3个>.md` + `state/research_state.json`（blacklist 含失败方向）。
