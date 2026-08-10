"""M10: ai_ilt domain adapter — 领域入口、命令构造、路径解析 (PRD §5.3 / §23)。

基于 lithobench-main 实际 train.py / test.py 的参数接口构建受控命令。
通用核心不得包含 ICCAD 路径/固定图尺寸/特定模型名（Spec §23.2）。
"""

from __future__ import annotations

import os
from pathlib import Path

from orchestration._common import load_yaml
from orchestration.schema import AssessmentReport, ResearchGoal


class AIILTAdapter:
    domain = "ai_ilt"

    def __init__(self, framework_root: str | Path, domain_repo_root: str | Path | None = None):
        self.root = Path(framework_root)
        self._policy = load_yaml(Path(__file__).parent / "policy.yaml")
        self.repo_root = Path(domain_repo_root) if domain_repo_root else self._resolve_repo_root()
        self.python = "python"

    def _resolve_repo_root(self) -> Path:
        override = os.environ.get("AI_ILT_REPO_ROOT")
        if override:
            return Path(override).resolve()
        rel = self._policy.get("repo_root", "../../codes/lithobench-main")
        return (self.root / rel).resolve()

    # ------------------------------------------------------------------ #
    # 命令构造
    # ------------------------------------------------------------------ #

    def build_train_command(
        self,
        *,
        model: str,
        alias: str,
        image_size: int | None = None,
        benchmark: str | None = None,
        epochs: int | None = None,
        batch_size: int | None = None,
        njobs: int | None = None,
        pretrain: bool = True,
        output: str | None = None,
        load: str | None = None,
    ) -> list[str]:
        entry = self._policy["train_entrypoint"]
        benchmark = benchmark or self._policy["default_benchmark"]
        image_size = image_size or self._policy["default_image_size"]
        epochs = epochs if epochs is not None else self._policy["default_epochs"]
        batch_size = batch_size or self._policy["default_batch_size"]
        njobs = njobs if njobs is not None else 4
        output = output or self._policy["default_output"]
        cmd = [
            entry, "-m", model, "-a", alias, "-i", str(image_size),
            "-t", "ILT", "-o", output, "-s", benchmark,
            "-n", str(epochs), "-b", str(batch_size), "-j", str(njobs), "-p", str(pretrain),
        ]
        if load:
            cmd += ["-l", load]
        return cmd

    def build_test_command(
        self,
        *,
        model: str,
        alias: str,
        image_size: int | None = None,
        benchmark: str | None = None,
        output: str | None = None,
        load: str | None = None,
        shots: bool = False,
        no_finetune: bool = False,
    ) -> list[str]:
        entry = self._policy["test_entrypoint"]
        benchmark = benchmark or self._policy["default_benchmark"]
        image_size = image_size or self._policy["default_image_size"]
        output = output or self._policy["default_output"]
        cmd = [
            entry, "-m", model, "-a", alias, "-i", str(image_size),
            "-t", "ILT", "-o", output, "-s", benchmark,
        ]
        if load:
            cmd += ["-l", load]
        if shots:
            cmd += ["--shots"]
        if no_finetune:
            cmd += ["--no-finetune"]
        return cmd

    # ------------------------------------------------------------------ #
    # 参数白名单校验（preflight config_schema 的注入校验器）
    # ------------------------------------------------------------------ #

    def validate_config(self, changes: dict) -> tuple[bool, list[str]]:
        """校验 plan.changes 中的键在 tunable_params 白名单内且值类型/范围合法。"""
        errors: list[str] = []
        allowed = {p["name"] for section in self._policy["tunable_params"].values() for p in section}
        for key, val in changes.items():
            if key in {"smoke", "entrypoint", "output", "seed"}:
                continue  # 框架级透传键
            if key not in allowed:
                errors.append(f"参数 {key} 不在可调白名单")
                continue
            spec = next(p for p in
                        (p for section in self._policy["tunable_params"].values() for p in section)
                        if p["name"] == key)
            if spec["type"] == "bool":
                if not isinstance(val, bool):
                    errors.append(f"{key} 应为 bool")
            elif spec["type"] == "int":
                if isinstance(val, bool) or not isinstance(val, int):
                    errors.append(f"{key} 应为 int")
                elif spec.get("min") is not None and val < spec["min"]:
                    errors.append(f"{key} 低于 min {spec['min']}")
                elif spec.get("max") is not None and val > spec["max"]:
                    errors.append(f"{key} 高于 max {spec['max']}")
            elif spec["type"] == "float":
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    errors.append(f"{key} 应为 float")
                elif spec.get("min") is not None and val < spec["min"]:
                    errors.append(f"{key} 低于 min {spec['min']}")
        return (len(errors) == 0, errors)

    def list_model_variants(self) -> list[dict]:
        return self._policy.get("model_variants", [])

    def metric_schema(self) -> dict:
        return self._policy.get("planning", {}).get("metrics", {})

    def assessment_probes(self, goal: ResearchGoal) -> list[dict]:
        return list(self._policy.get("planning", {}).get("assessment_probes", []))

    def direction_catalog(self, goal: ResearchGoal, assessment: AssessmentReport) -> list[dict]:
        return list(self._policy.get("planning", {}).get("directions", []))

    def candidate_catalog(
        self, direction_id: str, goal: ResearchGoal, assessment: AssessmentReport
    ) -> list[dict]:
        candidates = self._policy.get("planning", {}).get("candidates", {})
        return list(candidates.get(direction_id, []))

    def validate_plan_change(self, change: dict) -> tuple[bool, list[str]]:
        errors: list[str] = []
        directions = {
            row["direction_id"] for row in self._policy.get("planning", {}).get("directions", [])
        }
        if change.get("direction_id") not in directions:
            errors.append(f"AI-ILT policy has no direction {change.get('direction_id')}")
        allowed_actions = {"PROMOTE", "KEEP", "DEPRIORITIZE", "PAUSE", "EXHAUST", "CONFIRM"}
        if change.get("action") not in allowed_actions:
            errors.append(f"unsupported AI-ILT plan action {change.get('action')}")
        score = change.get("priority_score")
        if score is not None and (not isinstance(score, (int, float)) or not 0 <= score <= 1):
            errors.append("priority_score must be between 0 and 1")
        return not errors, errors
