# model-optimize-loop

Loop Engineering for AI Research — 第一个场景：AI-ILT（在 `D:\codesforOpenCode\codes\lithobench-main` 上持续调优 ILT 模型）。

**停止手动 prompt。设计一个 loop，让它替你持续做科研。**

## 这是什么

一个 **Loop Engineering 框架**：Claude Code 窗口是每轮循环的推理执行器（读证据 → 形成假设 → 改代码 → 决策），Python `orchestration/` 是确定性守卫层（状态机 / 策略 / 记账 / 预检 / 审查）。核心循环：

```
Observe → Diagnose → Plan → Execute → Evaluate → Review → Learn
```

设计依据：[PRD.md](PRD.md)（决策日志 + 模块接口 + Schema + 构建顺序）。领域约定：[CLAUDE.md](CLAUDE.md)。

## 前置条件

- 两个 git 仓库已就绪：
  - 本框架：`D:\codesforOpenCode\model-optimize-loop`
  - 领域代码：`D:\codesforOpenCode\codes\lithobench-main`（baseline 已提交）
- Python 3.10+，`pip install -e .[dev]`（pydantic / PyYAML / pytest / ruff）。

## 开始一个研究循环

在 `model-optimize-loop` 目录启动 Claude Code，然后：

```
/loop-start
```

`skills/kickoff/SKILL.md` 会**主动逐问收集**所有 loop 需要的信息（主/次指标、交换率、预算、Baseline、冻结范围、审批模式、执行后端、停止条件，均带默认值），校验后写入 `state/research_goal.json`，然后进入 Experiment Skill 的自动多轮循环。

## 状态与产物

| 位置 | 内容 |
|---|---|
| `state/research_goal.json` | 当前科研目标（kickoff 产物） |
| `state/research_state.json` | 当前状态 checkpoint |
| `registry/experiments.db` | SQLite 全量实验档案 |
| `memory/episodic/` | 每实验情景摘要（200–500 字） |
| `reports/` | Markdown 实验报告 |
| `workspaces/` | 代码级实验 worktree |

## 完整规范

见 [PRD.md](PRD.md)（含 Q1–Q10 决策日志、深模块清单、Schema、kickoff intake 设计、参考代码映射、实现指引）。
