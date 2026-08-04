"""M3: approval_gate — 风险 → 审批判定 (PRD §4.3 M3 / §4.5, Spec §9.4)。

L0/L1 免审；L2 视策略（默认放行，但校验实验类型风险一致性）；L3 建议审（risk_based 放行，
manual 等人工）；L4 强制审；L5 硬拒（Agent 不得执行）。
"""

from __future__ import annotations

from pathlib import Path

from orchestration._common import load_yaml
from orchestration.schema import ExperimentPlan

VERDICT_APPROVED = "approved"
VERDICT_REJECTED = "rejected"
VERDICT_WAITING = "waiting_human"


class ApprovalGate:
    def __init__(self, framework_root: str | Path):
        self.root = Path(framework_root)
        self.approval_policy = load_yaml(self.root / "policies" / "approval_policy.yaml")
        self.experiment_policy = load_yaml(self.root / "policies" / "experiment_policy.yaml")

    def recommended_risk(self, experiment_type: str) -> str | None:
        """实验类型 → 推荐风险等级（experiment_policy）。"""
        et = self.experiment_policy.get("experiment_types", {}).get(experiment_type)
        return et.get("risk_level") if et else None

    def check(self, plan: ExperimentPlan, *, approval_mode: str = "risk_based") -> str:
        """返回 approved / rejected / waiting_human。"""
        risk = plan.risk_level

        # 风险一致性：若计划风险低于类型推荐 → 升级到推荐风险
        recommended = self.recommended_risk(plan.type)
        if recommended and _risk_index(risk) < _risk_index(recommended):
            risk = recommended

        req = self.approval_policy.get("risk_levels", {}).get(risk, {"required": "never"})
        required = req.get("required", "never")

        if risk == "L5" or required == "hard_deny":
            return VERDICT_REJECTED
        if required == "never":
            return VERDICT_APPROVED
        if required == "mandatory":
            return VERDICT_WAITING
        if required == "recommended":
            # L3 建议审: manual 模式等人工, risk_based 放行（晋级时独立只读审查）
            return VERDICT_WAITING if approval_mode == "manual" else VERDICT_APPROVED
        if required == "policy":
            # L2 视策略: 假设要求等已在 schema 强校验; 默认放行
            return VERDICT_APPROVED
        return VERDICT_APPROVED


def _risk_index(level: str) -> int:
    return int(level[1:]) if len(level) == 2 and level[0] == "L" else 5
