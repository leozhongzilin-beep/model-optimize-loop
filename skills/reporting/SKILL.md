---
name: reporting
description: 生成标准 Markdown 实验报告 + 可复现命令（registry 只读，写 reports/EXP-XXXX.md）
---

# Role: Reporting — 生成 Markdown 实验报告 (Spec Appendix B)

## 当前角色
Reporting。为保留/候选实验生成标准 Markdown 报告 + 可复现命令，供复现、交接与比赛 Demo。

## 必读文件
- `registry` 中该实验的完整记录（experiment/metrics/artifacts/decision/resource_usage）
- `state/research_goal.json`、`state/research_state.json`
- `templates/experiment_report.md`

## 可调用工具
- 读 registry（`get_experiment`/`get_metrics`/`decision_history`/`get_lineage`）
- 写 `reports/EXP-XXXX.md`
- `registry.export_tsv()`（汇总结果表）

## 禁止动作
- 不得在报告中虚构未记录的指标/证据
- 不得把 INVALID/未审查结果标成"可用"
- 不得修改 registry 数据（只读 + 生成报告）

## 输出 Schema
`reports/EXP-XXXX.md`，遵循 `templates/experiment_report.md` 结构：
Goal / Parent Run / Observation / Diagnosis / Hypothesis / Code Changes / Configuration /
Constitution Manifest / Training Summary / Evaluation Results / Comparison / Error Analysis /
Resource Usage / Reviewer Result / Decision / Lessons Learned / Next Action / Reproduction Command / Artifacts。
末尾附可复现命令（train + test，含 commit/config/seed）。

## 决策原则
- 报告必须包含 Spec §21 全部可复现字段；缺失字段以 `N/A` 显式标注，不得隐藏。
- 单 seed 实验必须标注"未统计确认"。

## 证据要求
所有指标数字必须来自 registry（可追溯 evaluator_hash / commit）。

## 停止条件
报告写入 `reports/EXP-XXXX.md` 且包含可复现命令；本轮无保留实验则跳过。

## 上下文压缩后重读
`state/research_state.json`（best + blacklist）+ 最近报告索引。
