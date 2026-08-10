"""M4: preflight — 训练前的确定性守卫 (PRD §4.3 M4, Spec §11)。

检查项（Spec §11）：immutable_paths、protected_symbols（AST/函数 hash）、config schema、
Constitution manifest hash、数据集 manifest、单元测试(可选)、smoke test(可选)、显存预估(可选)、
输出写权限、随机种子记录、环境快照。

输出：PreflightReport {status, checks[], warnings[], approved_to_run}。
"""

from __future__ import annotations

import ast
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from orchestration._common import (
    any_path_matches,
    load_json,
    load_yaml,
    sha256_file,
    sha256_text,
)
from orchestration.schema import ExperimentPlan

# M4 diagnosability 契约：训练脚本改动判断（train.py / train_*.py / *_train.py）。
# 只匹配明确的训练脚本命名约定，避免 "training_utils.py" 等**包含** train 的辅助模块
# 被误判为训练脚本（M2，code-review）——契约检查不该阻断非训练改动。
_TRAIN_SCRIPT_RE = re.compile(
    r"(?:^|[/\\])(?:train(?:_[^/\\]*)?\.py|[^/\\]*_train\.py)$",
    re.IGNORECASE,
)

ConfigValidator = Callable[[dict[str, Any]], tuple[bool, list[str]]]


class PreflightReport(dict):
    """{status, checks[], warnings[], approved_to_run}。"""

    def __init__(self, status: str, checks: list[dict], warnings: list[str]):
        super().__init__(
            status=status,
            checks=checks,
            warnings=warnings,
            approved_to_run=status == "PASSED",
        )


# --------------------------------------------------------------------------- #
# 受保护符号：AST 函数源码 hash
# --------------------------------------------------------------------------- #


def _find_func(tree: ast.Module, name: str) -> ast.AST | None:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


def _find_method(tree: ast.Module, class_name: str, method: str) -> ast.AST | None:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == method:
                    return sub
    return None


def symbol_hashes(path: Path, symbols: list[str]) -> dict[str, str]:
    """file 中指定符号的源码 hash。未找到的符号不计入（调用方据此判定契约破坏）。"""
    if not path.exists():
        return {}
    src = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return {}
    out: dict[str, str] = {}
    for sym in symbols:
        if "." in sym:
            cls, method = sym.split(".", 1)
            node = _find_method(tree, cls, method)
        else:
            node = _find_func(tree, sym)
        if node is not None:
            seg = ast.get_source_segment(src, node) or ast.unparse(node)
            out[sym] = sha256_text(seg)
    return out


# --------------------------------------------------------------------------- #
# Constitution manifest
# --------------------------------------------------------------------------- #


def compute_manifest(framework_root: Path, domain_root: Path) -> dict[str, str]:
    """Constitution manifest (Spec §6.5)。

    - immutable_manifest_hash: immutable_paths.yaml + protected_symbols.yaml 内容 hash
    - evaluation_contract_hash: evaluation_contract.yaml + contract_files 内容 hash
    - dataset_manifest_hash: dataset 文件（*_targets*.pt / benchmark 下）hash（简化：首文件采样）
    """
    imm = sha256_text(
        (framework_root / "constitution" / "immutable_paths.yaml").read_text(encoding="utf-8")
        + (framework_root / "constitution" / "protected_symbols.yaml").read_text(encoding="utf-8")
    )
    contract_yaml = framework_root / "constitution" / "evaluation_contract.yaml"
    contract = load_yaml(contract_yaml)
    contract_text = contract_yaml.read_text(encoding="utf-8")
    for rel in contract.get("contract_files", []):
        f = domain_root / rel
        if f.exists():
            contract_text += f"{rel}:{sha256_file(f)}"
    ev = sha256_text(contract_text)
    # 数据集 manifest：MetalSet targets + benchmark 首目录采样（不遍历大目录）
    ds_parts: list[str] = []
    for pat in contract.get("dataset_manifest_sources", []):
        hits = sorted(domain_root.glob(pat))[:5]
        for h in hits:
            ds_parts.append(f"{h.relative_to(domain_root)}:{h.stat().st_size}")
    ds = sha256_text("\n".join(ds_parts))
    return {
        "constitution_version": contract.get("version", "1"),
        "immutable_manifest_hash": imm,
        "evaluation_contract_hash": ev,
        "dataset_manifest_hash": ds,
    }


# --------------------------------------------------------------------------- #
# Preflight
# --------------------------------------------------------------------------- #


class Preflight:
    def __init__(
        self,
        framework_root: str | Path,
        domain_repo_root: str | Path | None = None,
        config_validator: ConfigValidator | None = None,
        phase_manager=None,
    ):
        self.root = Path(framework_root)
        self.domain_root = Path(domain_repo_root) if domain_repo_root else self._resolve_domain_root()
        self.config_validator = config_validator
        self.immutable = load_yaml(self.root / "constitution" / "immutable_paths.yaml")
        self.protected = load_yaml(self.root / "constitution" / "protected_symbols.yaml")
        self._baseline_file = self.root / "state" / "protected_symbol_baseline.json"
        self._manifest_file = self.root / "state" / "constitution_manifest.json"
        self.phase_manager = phase_manager

    def _resolve_domain_root(self) -> Path:
        try:
            dom = load_yaml(self.root / "policies" / "domain" / "ai_ilt.yaml")
            rel = dom.get("repo_root", "../codes/lithobench-main")
        except Exception:
            rel = "../codes/lithobench-main"
        return (self.root / rel).resolve()

    # -- immutable paths -------------------------------------------------- #

    def _check_immutable_paths(self, changed_files: list[str]) -> dict:
        deny = self.immutable.get("deny_write", [])
        violations = [f for f in changed_files if any_path_matches(deny, f)]
        if violations:
            return {"name": "immutable_paths", "status": "FAIL", "detail": f"改动了不可变文件: {violations}"}
        return {"name": "immutable_paths", "status": "PASS"}

    # -- protected symbols ------------------------------------------------ #

    def _load_baseline(self) -> dict[str, dict[str, str]]:
        if self._baseline_file.exists():
            import json

            with self._baseline_file.open("r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    def _save_baseline(self, baseline: dict[str, dict[str, str]]) -> None:
        import json

        self._baseline_file.parent.mkdir(parents=True, exist_ok=True)
        with self._baseline_file.open("w", encoding="utf-8") as f:
            json.dump(baseline, f, ensure_ascii=False, indent=2)

    def _check_protected_symbols(self) -> dict:
        baseline = self._load_baseline()
        current: dict[str, dict[str, str]] = {}
        for entry in self.protected.get("protected_symbols", []):
            rel = entry["file"]
            f = self.domain_root / rel
            current[rel] = symbol_hashes(f, entry.get("symbols", []))
        if not baseline:
            # 首次记录基线
            self._save_baseline(current)
            return {"name": "protected_symbols", "status": "PASS", "detail": "首轮记录符号基线"}
        # 比对：任一已记录符号 hash 变化 → FAIL
        changed: list[str] = []
        for rel, syms in baseline.items():
            for sym, h in syms.items():
                cur = current.get(rel, {}).get(sym)
                if cur is None or cur != h:
                    changed.append(f"{rel}::{sym}")
        # 基线符号从文件中消失也视为变化
        for rel, syms in current.items():
            if rel in baseline and not syms:
                changed.append(f"{rel}::(文件已空/解析失败)")
        if changed:
            return {"name": "protected_symbols", "status": "FAIL", "detail": f"受保护符号 hash 变化: {changed}"}
        return {"name": "protected_symbols", "status": "PASS"}

    # -- config schema ---------------------------------------------------- #

    def _check_config_schema(self, changes: dict[str, Any]) -> dict:
        if self.config_validator is None:
            return {"name": "config_schema", "status": "PASS", "detail": "无领域 schema 校验器（跳过）"}
        ok, errors = self.config_validator(changes)
        if not ok:
            return {"name": "config_schema", "status": "FAIL", "detail": "; ".join(errors)}
        return {"name": "config_schema", "status": "PASS"}

    # -- constitution manifest -------------------------------------------- #

    def _check_manifest(self) -> dict:
        current = compute_manifest(self.root, self.domain_root)
        if not self._manifest_file.exists():
            import json

            with self._manifest_file.open("w", encoding="utf-8") as f:
                json.dump(current, f, ensure_ascii=False, indent=2)
            return {"name": "constitution_manifest", "status": "PASS", "detail": "首轮记录 manifest"}
        import json

        baseline = json.loads(self._manifest_file.read_text(encoding="utf-8"))
        drift = {k: (baseline.get(k), v) for k, v in current.items() if baseline.get(k) != v}
        if drift:
            return {
                "name": "constitution_manifest",
                "status": "FAIL",
                "detail": f"Constitution drift: {drift} → INVALID_BY_CONSTITUTION_DRIFT",
            }
        return {"name": "constitution_manifest", "status": "PASS"}

    # -- seed / 输出写权限 / 环境 ----------------------------------------- #

    def _check_seed(self, config: dict[str, Any], plan: ExperimentPlan) -> dict:
        seed = config.get("seed")
        if seed is None and plan.changes.get("seed") is None:
            return {"name": "seed_recorded", "status": "WARN", "detail": "未记录随机种子"}
        return {"name": "seed_recorded", "status": "PASS", "detail": f"seed={seed or plan.changes.get('seed')}"}

    def _check_output_writable(self, output_dir: str | None) -> dict:
        target = Path(output_dir) if output_dir else self.domain_root / "dev"
        if target.exists() and not os_access_ok(target):
            return {"name": "output_writable", "status": "FAIL", "detail": f"输出目录不可写: {target}"}
        return {"name": "output_writable", "status": "PASS", "detail": str(target)}

    def _check_environment(self) -> dict:
        import json

        snapshot = {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "torch": _mod_version("torch"),
            "numpy": _mod_version("numpy"),
            "cuda_available": _cuda_available(),
        }
        self._env_snapshot = snapshot
        return {"name": "environment_snapshot", "status": "PASS", "detail": json.dumps(snapshot)}

    def _check_smoke(self, plan: ExperimentPlan) -> dict:
        # 仅当 plan.changes 显式请求 smoke 时执行 entrypoint --help
        if not plan.changes.get("smoke"):
            return {"name": "smoke_test", "status": "PASS", "detail": "未请求 smoke test（跳过）"}
        entry = self.domain_root / plan.changes.get("entrypoint", "lithobench/train.py")
        if not entry.exists():
            return {"name": "smoke_test", "status": "FAIL", "detail": f"entrypoint 不存在: {entry}"}
        try:
            r = subprocess.run(
                [shutil.which("python") or "python", str(entry), "--help"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            ok = r.returncode == 0
            return {"name": "smoke_test", "status": "PASS" if ok else "FAIL", "detail": f"exit={r.returncode}"}
        except subprocess.TimeoutExpired:
            return {"name": "smoke_test", "status": "FAIL", "detail": "smoke test 超时"}

    # -- diagnosability 契约（M4）-------------------------------------------- #

    def _check_diagnosability(self, plan: ExperimentPlan, changed_files: list[str]) -> dict:
        """diagnosability 契约（归因闭环 PRD §5/Q3）：每 epoch 聚合行 + best checkpoint = 硬性准入。

        - 训练脚本（train*.py / entrypoint）缺失 → FAIL（REJECT_INSTRUMENTATION）
        - 非训练脚本改动（配置/模型文件）→ 跳过（PASS），不误伤纯超参实验
        """
        from orchestration.instrumenter import check_diagnosability

        target = self._training_script(plan, changed_files)
        if target is None:
            return {"name": "diagnosability", "status": "PASS", "detail": "无训练脚本改动（跳过契约检查）"}
        path = self.domain_root / target
        if not path.exists():
            return {
                "name": "diagnosability", "status": "FAIL",
                "detail": f"训练脚本不存在: {target} → REJECT_INSTRUMENTATION",
            }
        src = path.read_text(encoding="utf-8", errors="replace")
        facts = check_diagnosability(src)
        missing = [k for k in ("per_epoch_eval", "best_checkpoint") if not facts[k]]
        if not missing:
            return {"name": "diagnosability", "status": "PASS", "detail": f"契约满足: {target}"}
        # M4（code-review）：best_checkpoint 缺失时 instrumenter 无法合成（只能注入评估打印），
        # 无论是否可调整都只能 REJECT_INSTRUMENTATION——不得用"可自动调整"误导 agent 以为能自动修复。
        if "best_checkpoint" in missing:
            return {
                "name": "diagnosability", "status": "FAIL",
                "detail": (f"缺 {missing}（best checkpoint 无法由 instrumenter 合成，须模型作者补充）"
                           f" → REJECT_INSTRUMENTATION: {target}"),
            }
        # 仅缺 per_epoch_eval：instrumenter 可注入改写副本，但 preflight 阻断确认（不得静默放过）
        if facts["adjustable"]:
            return {
                "name": "diagnosability", "status": "FAIL",
                "detail": (f"缺 {missing}，可经 instrumenter 注入改写副本（改写后须重新 preflight）: {target}"),
            }
        return {
            "name": "diagnosability", "status": "FAIL",
            "detail": f"缺 {missing}，不可自动调整 → REJECT_INSTRUMENTATION: {target}",
        }

    def _training_script(self, plan: ExperimentPlan, changed_files: list[str]) -> str | None:
        """定位训练脚本：显式 entrypoint 优先；否则 changed_files 中匹配 train*.py 的文件。"""
        entry = plan.changes.get("entrypoint")
        if isinstance(entry, str) and entry:
            return entry
        for f in changed_files:
            if _TRAIN_SCRIPT_RE.search(f):
                return f
        return None

    # -- 主入口 ------------------------------------------------------------ #

    def _check_phase_policy(self, experiment_type: str) -> dict:
        """Deterministic phase policy gate — rejects wrong experiment types."""
        if self.phase_manager is None:
            return {"name": "phase_policy", "status": "PASS",
                    "detail": "Phase manager not configured; skipping phase check"}
        verdict = self.phase_manager.check_experiment(experiment_type)
        if verdict == "allowed":
            return {"name": "phase_policy", "status": "PASS",
                    "detail": f"Experiment type {experiment_type} allowed in phase {self.phase_manager.current_phase}"}
        return {"name": "phase_policy", "status": "FAIL", "detail": verdict}

    def run(
        self,
        plan: ExperimentPlan,
        changed_files: list[str] | None = None,
        config: dict[str, Any] | None = None,
    ) -> PreflightReport:
        config = config or {}
        if changed_files is None:
            changed_files = self._detect_changes()
        checks = [
            self._check_phase_policy(plan.type),  # Phase policy FIRST
            self._check_immutable_paths(changed_files),
            self._check_protected_symbols(),
            self._check_config_schema(plan.changes),
            self._check_manifest(),
            self._check_seed(config, plan),
            self._check_output_writable(config.get("output") or plan.changes.get("output")),
            self._check_environment(),
            self._check_smoke(plan),
            self._check_diagnosability(plan, changed_files),
        ]
        warnings = [c["detail"] for c in checks if c["status"] == "WARN"]
        failed = [c for c in checks if c["status"] == "FAIL"]
        status = "FAILED" if failed else "PASSED"
        return PreflightReport(status, checks, warnings)

    def _detect_changes(self) -> list[str]:
        """基于 domain repo git 检测已改动文件。非 git 仓库返回 []。"""
        from orchestration._common import changed_files

        return changed_files(self.domain_root)

    @property
    def env_snapshot(self) -> dict:
        return getattr(self, "_env_snapshot", {})


def os_access_ok(path: Path) -> bool:
    """尽力而为的写权限检查（Windows 下 os.access 语义不可靠，用父目录存在性兜底）。"""
    if not path.exists():
        return path.parent.exists()
    try:
        return os_access_ok_probe(path)
    except Exception:
        return True


def os_access_ok_probe(path: Path) -> bool:
    import os

    return os.access(path, os.W_OK)


def _mod_version(name: str) -> str | None:
    try:
        mod = __import__(name)
        return getattr(mod, "__version__", "unknown")
    except Exception:
        return None


def _cuda_available() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# CLI 入口（CLAUDE.md: `python -m orchestration.preflight --plan <json>`）
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    """CLI 入口。

    - ``--check-manifest``      打印 Constitution manifest 并退出（exit 0）
    - ``--plan <json>``         运行 preflight 并输出报告（approved_to_run → exit 0，否则 exit 1）
    - 无参数                     打印帮助（exit 2）
    """
    import argparse
    import json

    from orchestration.schema import ExperimentPlan

    parser = argparse.ArgumentParser(description="Training preflight guard (PRD §4.3 M4)")
    parser.add_argument("--framework-root", default=None, help="framework root（默认本仓库根）")
    parser.add_argument("--domain-root", default=None, help="domain repo root（默认从 ai_ilt.yaml repo_root 解析）")
    parser.add_argument("--check-manifest", action="store_true", help="打印 Constitution manifest 并退出")
    parser.add_argument("--plan", default=None, help="experiment_plan.json 路径")
    parser.add_argument("--changed-files", default="", help="逗号分隔的已改动文件（覆盖 git 自动检测）")
    args = parser.parse_args(argv)

    root = Path(args.framework_root) if args.framework_root else Path(__file__).resolve().parents[1]
    pf = Preflight(root, domain_repo_root=args.domain_root)

    if args.check_manifest:
        print(json.dumps(compute_manifest(pf.root, pf.domain_root), ensure_ascii=False, indent=2))
        return 0
    if args.plan:
        data = load_json(args.plan)
        plan = ExperimentPlan.model_validate(data)
        changed = [f for f in args.changed_files.split(",") if f] if args.changed_files else None
        report = pf.run(plan, changed_files=changed)
        print(json.dumps(dict(report), ensure_ascii=False, indent=2))
        return 0 if report["approved_to_run"] else 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
