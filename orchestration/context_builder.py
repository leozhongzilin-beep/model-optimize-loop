"""M9: context_builder — 每轮最小上下文包 (PRD §4.3 M9, Spec §18.3)。

只加载：宪法摘要、当前 Goal、Best Run、最近 3–5 实验、相关语义记忆、代码结构摘要、资源状态、当前 skill。
禁止默认加载全部历史聊天与全部实验报告。输出 `state/context_bundle.md`（Experiment Skill 每轮首读）。
"""

from __future__ import annotations

from pathlib import Path

from orchestration._common import load_yaml
from orchestration.schema import ResearchGoal, ResearchState

MAX_RECENT_EXPERIMENTS = 5
MAX_RELEVANT_MEMORY = 3


class ContextBuilder:
    def __init__(self, framework_root: str | Path, domain_repo_root: str | Path | None = None):
        self.root = Path(framework_root)
        self.domain_root = Path(domain_repo_root) if domain_repo_root else self._resolve_domain_root()

    def _resolve_domain_root(self) -> Path:
        try:
            dom = load_yaml(self.root / "policies" / "domain" / "ai_ilt.yaml")
            rel = dom.get("repo_root", "../codes/lithobench-main")
        except Exception:
            rel = "../codes/lithobench-main"
        return (self.root / rel).resolve()

    # ------------------------------------------------------------------ #

    def _constitution_summary(self) -> str:
        try:
            text = (self.root / "constitution" / "constitution.md").read_text(encoding="utf-8")
            # 提取前 40 行作为摘要（宪法其余部分按需读取）
            return "\n".join(text.splitlines()[:40])
        except Exception:
            return "（无法读取 constitution.md）"

    def _code_structure_summary(self) -> str:
        """领域仓库顶层结构摘要（不递归深扫）。"""
        lines: list[str] = []
        for child in sorted(self.domain_root.iterdir()) if self.domain_root.exists() else []:
            if child.is_dir():
                lines.append(f"  {child.name}/")
            else:
                lines.append(f"  {child.name}")
        return "\n".join(lines) or "（领域仓库为空/不可达）"

    def build(
        self,
        *,
        goal: ResearchGoal,
        state: ResearchState,
        recent_experiments: list[dict] | None = None,
        relevant_memory: list[tuple[str, str]] | None = None,
        code_structure: str | None = None,
        resource_status: dict | None = None,
        current_skill: str = "experiment",
    ) -> str:
        """渲染最小上下文 bundle（markdown）。"""
        recent = (recent_experiments or [])[:MAX_RECENT_EXPERIMENTS]
        memory = (relevant_memory or [])[:MAX_RELEVANT_MEMORY]
        code = code_structure or self._code_structure_summary()

        best = state.best_run
        best_line = (
            f"- **Best Run**: `{best.experiment_id}` — EPE={best.metrics.get('EPE', '?')} "
            f"commit={best.commit or 'N/A'} single_seed={best.single_seed}"
            if best
            else "- **Best Run**: 无"
        )

        lines = [
            "# Context Bundle（本轮最小上下文）",
            "",
            f"> 生成时间: {state.updated_at or 'N/A'} | 当前 skill: `{current_skill}`",
            "",
            "## 1. Constitution 摘要",
            "```",
            self._constitution_summary(),
            "```",
            "",
            "## 2. 当前 Goal",
            f"- goal_id: `{goal.goal_id}`  status: {state.status}",
            f"- 主指标: **{goal.primary_metric.name}** (direction={goal.primary_metric.direction}, "
            f"target={goal.primary_metric.target}, min_improvement={goal.primary_metric.min_improvement})",
            f"- 次指标: {[f'{s.name}(max_regress={s.max_standalone_regress})' for s in goal.secondary_metrics]}",
            f"- 预算: iterations={state.iterations_used}/{goal.constraints.max_iterations}  "
            f"gpu_hours={state.gpu_hours_used:.1f}/{goal.constraints.max_gpu_hours}  "
            f"no_improvement_rounds={state.no_improvement_rounds}/{goal.stop_policy.no_improvement_rounds}",
            f"- 黑名单: {state.blacklist or '空'}",
            "",
            "## 3. Best Run 与 Baseline",
            best_line,
            f"- Baseline run: `{state.baseline_run or 'N/A'}`",
            "",
            "## 4. 最近实验",
        ]
        if recent:
            for exp in recent:
                lines.append(
                    f"- `{exp.get('experiment_id')}` [{exp.get('type')}] status={exp.get('status')} "
                    f"commit={exp.get('commit') or '-'}"
                )
        else:
            lines.append("- 无最近实验（首轮）")

        lines += [
            "",
            "## 5. 相关记忆",
        ]
        if memory:
            for title, content in memory:
                lines.append(f"- **{title}**: {content[:200]}")
        else:
            lines.append("- 无")

        lines += [
            "",
            "## 6. 代码结构摘要",
            "```",
            code,
            "```",
            "",
            "## 7. 资源状态",
        ]
        if resource_status:
            for k, v in resource_status.items():
                lines.append(f"- {k}: {v}")
        else:
            lines.append("- 未采集")
        lines += [
            "",
            "## 8. 本轮到读",
            "- `constitution/constitution.md`（全量）",
            "- `state/research_goal.json` + `state/active_run.json`",
            f"- `skills/{current_skill}/SKILL.md`",
            "- 生效 policy：`policies/global_policy.yaml` + domain/goal policy",
            "",
        ]
        return "\n".join(lines)

    def write_bundle(self, markdown: str) -> str:
        path = self.root / "state" / "context_bundle.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")
        return str(path)
