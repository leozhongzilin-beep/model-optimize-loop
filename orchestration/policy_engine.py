"""M2: policy_engine — 三层策略合并 → PermissionEnvelope (PRD §4.3 M2 / §4.5, Spec §16)。

优先级链（Spec §16.2 收敛为三层，见 PRD Q11）: Constitution > Domain > Experiment。
- constitution: 硬边界（不可变路径/符号/契约），human_override 作为运行时修订并入同层。
- domain: 领域可调范围（领域 policy 的 action_rules + frozen_paths）。
- experiment: 运行时注入——本轮实验声明的 changed_files（load(changed_files=...)）。

合并规则：命中 constitution deny → denied；命中 domain deny → denied；
命中 allowed（constitution/domain allow + experiment 声明）→ allowed（L4 需审批）；
否则默认拒绝。
- load(goal, risk_level, changed_files) -> PermissionEnvelope：加载全部层并合并。
- resolve_conflict(layers) -> merged：同 specificity 时高优先级层胜出。
- evaluate(action, path, envelope) -> allowed / denied / needs_approval。
"""

from __future__ import annotations

from pathlib import Path

from orchestration._common import any_path_matches, load_yaml, path_matches
from orchestration.decision_engine import metric_policy_dict
from orchestration.schema import PermissionEnvelope, ResearchGoal

LAYER_PRIORITY = ["constitution", "domain", "experiment"]


class PolicyEngine:
    """按层加载 policies/constitution 并构建权限包。"""

    def __init__(self, framework_root: str | Path):
        self.root = Path(framework_root)
        self.rules: dict[str, list[dict]] = {layer: [] for layer in LAYER_PRIORITY}

    # ------------------------------------------------------------------ #
    # 层加载
    # ------------------------------------------------------------------ #

    def _load_constitution(self) -> None:
        """Constitution 层 = immutable_paths.yaml + human_override 运行时修订（同层追加）。"""
        imm = load_yaml(self.root / "constitution" / "immutable_paths.yaml")
        for pat in imm.get("deny_write", []):
            self.rules["constitution"].append(
                {"id": f"constitution:deny:{pat}", "action": "write", "path_patterns": [pat], "verdict": "deny"}
            )
        for pat in imm.get("allow_write", []):
            self.rules["constitution"].append(
                {"id": f"constitution:allow:{pat}", "action": "write", "path_patterns": [pat], "verdict": "allow"}
            )
        # human_override：运行时人工修订，并入 constitution 层（与宪法同档最高优先级）
        hf = self.root / "state" / "human_override.json"
        if hf.exists():
            override = load_yaml(hf)
            for pat in override.get("deny_write", []):
                self.rules["constitution"].append(
                    {"id": f"override:deny:{pat}", "action": "write", "path_patterns": [pat], "verdict": "deny"}
                )
            for pat in override.get("allow_write", []):
                self.rules["constitution"].append(
                    {"id": f"override:allow:{pat}", "action": "write", "path_patterns": [pat], "verdict": "allow"}
                )

    def _load_domain(self, domain: str) -> None:
        df = self.root / "policies" / "domain" / f"{domain}.yaml"
        if not df.exists():
            return
        domain_policy = load_yaml(df)
        # 领域动作规则（与 constitution 冲突时 constitution 优先）
        for rule in domain_policy.get("action_rules", []):
            self.rules["domain"].append(
                {
                    "id": rule.get("id", "domain-rule"),
                    "action": rule.get("action", "write"),
                    "path_patterns": rule.get("path_patterns", []),
                    "verdict": rule.get("verdict", "deny"),
                    "risk_level": rule.get("risk_level"),
                }
            )
        # 领域冻结路径（domain 层 deny，低于 constitution）
        for pat in domain_policy.get("frozen_paths", []):
            self.rules["domain"].append(
                {"id": f"domain:frozen:{pat}", "action": "write", "path_patterns": [pat], "verdict": "deny"}
            )

    def _load_experiment(self, changed_files: list[str] | None) -> None:
        """Experiment 层：本轮实验声明的改动文件（运行时注入，最低优先级 allow）。"""
        for cf in changed_files or []:
            if cf:
                self.rules["experiment"].append(
                    {"id": f"experiment:declared:{cf}", "action": "write", "path_patterns": [cf], "verdict": "allow"}
                )

    def _load_goal(self, goal: ResearchGoal) -> None:
        # Goal 的冻结范围/停止条件在 build_envelope 中读取 goal 本身
        self._goal = goal

    def load(
        self,
        goal: ResearchGoal,
        risk_level: str | None = None,
        changed_files: list[str] | None = None,
    ) -> PermissionEnvelope:
        """加载全部层并输出 permission envelope。

        risk_level 影响审批标记；changed_files 注入 experiment 层（本轮声明改动）。
        """
        self._load_constitution()
        self._load_domain(goal.domain)
        self._load_experiment(changed_files)
        self._load_goal(goal)
        return self.build_envelope(goal, risk_level=risk_level)

    # ------------------------------------------------------------------ #
    # 合并与求值
    # ------------------------------------------------------------------ #

    def resolve_conflict(self, layers: list[dict]) -> dict | None:
        """同 specificity 时高优先级层胜出。入参: 匹配到的 rule dict 列表。"""
        if not layers:
            return None
        best = layers[0]
        for r in layers[1:]:
            if r["_specificity"] > best["_specificity"]:
                best = r
        return best

    def _find_deciding_rule(self, action: str, path: str) -> dict | None:
        matches = []
        for layer in LAYER_PRIORITY:
            for rule in self.rules.get(layer, []):
                if rule["action"] not in ("*", action):
                    continue
                spec_list = [len(p) for p in rule["path_patterns"] if path_matches(p, path)]
                if not spec_list:
                    continue
                matches.append(
                    {"rule": rule, "layer": layer, "_specificity": max(spec_list)}
                )
        return self.resolve_conflict(matches)

    def evaluate(
        self, action: str, path: str, envelope: PermissionEnvelope | None = None
    ) -> str:
        """返回 allowed / denied / needs_approval。

        依据：envelope 的 denied/allowed 列表（最终合并结果）+ 审批要求。
        """
        if envelope is not None:
            if action == "read":
                # 读不经过 write-deny 列表；Constitution allow_read "**" 默认放行
                return "allowed"
            if any_path_matches(envelope.denied_paths, path):
                return "denied"
            if any_path_matches(envelope.allowed_paths, path):
                if envelope.human_approval_required:
                    return "needs_approval"
                return "allowed"
            # write 未在允许列表 → 默认拒绝
            return "denied"
        deciding = self._find_deciding_rule(action, path)
        if deciding is None:
            return "allowed" if action == "read" else "denied"
        if deciding["rule"]["verdict"] == "deny":
            return "denied"
        return "allowed"

    # ------------------------------------------------------------------ #
    # Envelope 构建
    # ------------------------------------------------------------------ #

    def build_envelope(self, goal: ResearchGoal, risk_level: str | None = None) -> PermissionEnvelope:
        denied: list[str] = []
        allowed: list[str] = []
        tools: set[str] = set()

        # 执行权限（工具白名单）——global_policy.yaml 仅保留此部分
        gp = load_yaml(self.root / "policies" / "global_policy.yaml")
        tools.update(gp.get("tool_permissions", []))

        for layer in LAYER_PRIORITY:
            for rule in self.rules.get(layer, []):
                if rule["action"] != "write":
                    continue
                for pat in rule["path_patterns"]:
                    if rule["verdict"] == "deny" and pat not in denied and pat != "**":
                        denied.append(pat)
                    elif rule["verdict"] == "allow" and pat not in allowed:
                        allowed.append(pat)

        # 去掉 catch-all deny `**`（隐式默认拒绝，不显式列出），保留显式 deny
        stop = {
            "max_iterations": goal.constraints.max_iterations,
            "max_gpu_hours": goal.constraints.max_gpu_hours,
            "max_single_run_hours": goal.constraints.max_single_run_hours,
            "no_improvement_rounds": goal.stop_policy.no_improvement_rounds,
        }

        # L4 强制审: 写允许路径仍需审批; L5 硬拒由 denied_paths + gate 处理
        needs_approval = risk_level == "L4"
        return PermissionEnvelope(
            action="MODIFY_AND_RUN",
            allowed_paths=sorted(allowed),
            denied_paths=sorted(denied),
            tool_permissions=sorted(tools),
            human_approval_required=needs_approval,
            approval_level=risk_level,
            stop_after=stop,
            metric_policy=metric_policy_dict(goal),
            active_risk_level=risk_level,
            source_layers=[layer for layer in LAYER_PRIORITY if self.rules.get(layer)],
        )
