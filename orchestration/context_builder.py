"""M9: context_builder — 每轮最小上下文包 (PRD §4.3 M9, Spec §18.3)。

只加载：宪法摘要、当前 Goal、Best Run、最近 3–5 实验、相关语义记忆、代码结构摘要、资源状态、当前 skill。
禁止默认加载全部历史聊天与全部实验报告。输出 `state/context_bundle.md`（Experiment Skill 每轮首读）。
"""

from __future__ import annotations

from pathlib import Path

from orchestration._common import load_json, load_yaml
from orchestration.schema import ResearchGoal, ResearchPlan, ResearchState, StrategicReviewReport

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

    def _envelope_summary(self, goal: ResearchGoal) -> str:
        """生效权限包摘要（policy_engine.load）。失败时降级提示，不阻断 bundle。"""
        try:
            from orchestration.policy_engine import PolicyEngine

            env = PolicyEngine(self.root).load(goal)
            return (
                f"- allowed_paths: {', '.join(env.allowed_paths) or '（无）'}\n"
                f"- denied_paths: {', '.join(env.denied_paths) or '（无）'}\n"
                f"- tool_permissions: {', '.join(env.tool_permissions) or '（无）'}\n"
                f"- stop_after: {env.stop_after or {}}"
            )
        except Exception as e:
            return f"（无法生成 envelope: {e}）"

    def build(
        self,
        *,
        goal: ResearchGoal,
        state: ResearchState,
        recent_experiments: list[dict] | None = None,
        relevant_memory: list[tuple[str, str]] | None = None,
        experiences: list[dict] | None = None,
        code_structure: str | None = None,
        resource_status: dict | None = None,
        current_skill: str = "experiment",
        research_plan: ResearchPlan | None = None,
        last_strategic_review: StrategicReviewReport | None = None,
    ) -> str:
        """渲染最小上下文 bundle（markdown）。

        experiences: 匹配到的历史经验（learn）；未传则按主指标自动调用 match_experience。
        """
        recent = (recent_experiments or [])[:MAX_RECENT_EXPERIMENTS]
        memory = (relevant_memory or [])[:MAX_RELEVANT_MEMORY]
        code = code_structure or self._code_structure_summary()
        if experiences is None:
            try:
                from orchestration.learn import match_experience

                experiences = match_experience(
                    metric=goal.primary_metric.name,
                    top_k=3,
                    experience_file=self.root / "memory" / "experience.jsonl",
                )
            except Exception:
                experiences = []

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
            "## 3. 生效 Envelope（权限包）",
            self._envelope_summary(goal),
            "",
            "## 4. Best Run 与 Baseline",
            best_line,
            f"- Baseline run: `{state.baseline_run or 'N/A'}`",
            "",
            "## 5. 最近实验",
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
            "## 6. 相关记忆 / 历史经验 / 黑名单",
        ]
        if memory:
            for title, content in memory:
                lines.append(f"- **{title}**（语义记忆）: {content[:200]}")
        else:
            lines.append("- 语义记忆: 无")

        lines.append("**历史经验 (match_experience):**")
        if experiences:
            for exp in experiences:
                tag = "确认" if exp.get("confirmed") else ("受控" if exp.get("seed_controlled") else "单seed")
                neg = (
                    "负面"
                    if exp.get("outcome") == "negative"
                    else ("Pareto" if exp.get("primary_regressed") else "正面")
                )
                lines.append(
                    f"- `{exp.get('change_type')}` [{tag}/{neg}] "
                    f"delta={exp.get('delta_rel', 0):+.3f} match={exp.get('match_score', 0):.2f} — "
                    f"{exp.get('diagnosis', '')[:80]}"
                )
        else:
            lines.append("- 无匹配历史经验")

        bl = state.blacklist
        lines.append(f"**黑名单 (hard-block):** {bl if bl else '空'}")

        lines += [
            "",
            "## 7. 代码结构摘要",
            "```",
            code,
            "```",
            "",
            "## 8. 资源状态",
        ]
        if resource_status:
            for k, v in resource_status.items():
                lines.append(f"- {k}: {v}")
        else:
            lines.append("- 未采集")
        lines += [
            "",
            "## 9. 本轮到读（最小集）",
            "- 本 bundle = **唯一入口**（已内嵌宪法摘要 / Goal / Envelope / Best / 最近实验 / 记忆 / 代码结构 / 资源状态）",
            f"- `skills/{current_skill}/SKILL.md`（本轮角色协议）",
            "- 按需补充（仅当 bundle 缺失关键字段时）：`state/research_goal.json` / `state/research_state.json` / 生效 policy",
            "",
        ]
        if research_plan is not None:
            ordered = sorted(research_plan.directions, key=lambda d: (-d.priority_score, d.direction_id))
            lines += [
                "",
                "## 10. Strategic Research Plan",
                f"- plan: `{research_plan.plan_id}` v{research_plan.version} status={research_plan.status}",
                f"- stage: `{research_plan.current_stage_id}` direction: `{research_plan.current_direction_id}`",
                "- direction priority: " + ", ".join(
                    f"{d.direction_id}={d.priority_score:.2f}({d.status})" for d in ordered
                ),
            ]
            if last_strategic_review is not None:
                lines.append(
                    f"- last review: `{last_strategic_review.review_id}` trigger={last_strategic_review.trigger} "
                    f"confidence={last_strategic_review.confidence:.2f}"
                )
        return "\n".join(lines)

    def write_bundle(self, markdown: str) -> str:
        path = self.root / "state" / "context_bundle.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")
        return str(path)


# --------------------------------------------------------------------------- #
# CLI 入口（Experiment Skill: `python -m orchestration.context_builder`）
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    """从 state/research_goal.json + research_state.json 生成 state/context_bundle.md。

    exit 0 成功；exit 2 缺少 goal/state（未运行 /loop-start）。
    """
    import argparse
    import sys

    from orchestration.registry import Registry
    from orchestration.schema import ResearchGoal, ResearchState

    parser = argparse.ArgumentParser(description="Generate state/context_bundle.md (PRD §4.3 M9)")
    parser.add_argument("--framework-root", default=None, help="framework root（默认本仓库根）")
    parser.add_argument("--goal", default=None, help="research_goal.json 路径（默认 state/research_goal.json）")
    parser.add_argument("--state", default=None, help="research_state.json 路径（默认 state/research_state.json）")
    args = parser.parse_args(argv)

    root = Path(args.framework_root) if args.framework_root else Path(__file__).resolve().parents[1]
    goal_path = Path(args.goal) if args.goal else root / "state" / "research_goal.json"
    state_path = Path(args.state) if args.state else root / "state" / "research_state.json"
    if not goal_path.exists() or not state_path.exists():
        print(f"缺少 {goal_path} 或 {state_path} —— 请先运行 /loop-start 生成 goal", file=sys.stderr)
        return 2

    goal = ResearchGoal.model_validate(load_json(goal_path))
    state = ResearchState.model_validate(load_json(state_path))
    cb = ContextBuilder(root)
    recent: list[dict] = []
    try:
        reg = Registry(root / "registry")
        recent = reg.recent_experiments(5)
    except Exception:
        pass  # registry 未初始化时仅跳过最近实验
    md = cb.build(goal=goal, state=state, recent_experiments=recent)
    path = cb.write_bundle(md)
    print(f"context_bundle written: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
