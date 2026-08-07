"""pytest 共享 fixtures：临时最小框架树（自包含，不依赖真实仓库内容）。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

# 让 orchestration 可导入（pyproject pythonpath="." 在 pytest 生效前可能有偏差）
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IMMUTABLE_PATHS = """\
version: 1
deny_write:
  - "constitution/**"
  - "lithobench/**"
  - "**/evaluate.py"
  - "config/lithosimple.txt"
allow_read:
  - "**"
allow_write:
  - "**/dev/**"
  - "**/configs/**"
"""

GLOBAL_POLICY = """\
version: 1
tool_permissions: [filesystem.read, filesystem.write_scoped, git.diff, training.run]
"""

DOMAIN_POLICY = """\
version: 1
domain: ai_ilt
default_goal:
  primary_metric: { name: EPE, direction: minimize, target: null, min_improvement: 0.02 }
  secondary_metrics:
    - { name: L2, direction: minimize, max_standalone_regress: 0.10 }
    - { name: PVB, direction: minimize, max_standalone_regress: 0.05 }
  hard_constraints:
    - { name: runtime_ms, max: 30000 }
    - { name: peak_memory_gb, max: 22 }
  primary_floor: { EPE: null }
action_rules:
  - id: domain_allow_losses
    action: write
    path_patterns: ["**/losses/**"]
    verdict: allow
"""

APPROVAL_POLICY = """\
version: 1
mode: risk_based
risk_levels:
  L0: { required: never }
  L1: { required: never }
  L2: { required: policy }
  L3: { required: recommended }
  L4: { required: mandatory }
  L5: { required: hard_deny }
human_override_file: state/human_override.json
"""

EXPERIMENT_POLICY = """\
version: 1
experiment_types:
  BASELINE_REPRODUCTION: { risk_level: L0, require_hypothesis: false, require_confirmation: false }
  HYPERPARAMETER_SEARCH: { risk_level: L1, require_hypothesis: false, require_confirmation: false }
  LOSS_CHANGE: { risk_level: L2, require_hypothesis: true, require_confirmation: true }
  ARCHITECTURE_CHANGE: { risk_level: L3, require_hypothesis: true, require_confirmation: true }
  TRAINING_STRATEGY_CHANGE: { risk_level: L2, require_hypothesis: true, require_confirmation: false }
min_improvement_default: 0.02
"""


PROTECTED_SYMBOLS = """\
version: 1
protected_symbols:
  - file: "lithobench/evaluate.py"
    symbols: ["evalRaw"]
  - file: "lithobench/model.py"
    symbols: ["ModelILT.evaluate"]
"""

EVALUATION_CONTRACT = """\
version: 1
primary_metric: { name: EPE, direction: minimize }
secondary_metrics: [{ name: L2 }, { name: PVB }]
contract_files:
  - "lithobench/evaluate.py"
  - "config/lithosimple.txt"
dataset_manifest_sources: ["benchmark/ICCAD2013/M1_test*.glp", "dataset/**"]
"""

EVALUATE_PY = """\
def evalRaw(masksInit, targets):
    return [1.0], [2.0], [3.0]
"""


@pytest.fixture
def tmp_framework(tmp_path: Path) -> Path:
    """创建最小框架树，返回根路径。"""
    root = tmp_path / "framework"
    (root / "constitution").mkdir(parents=True)
    (root / "policies" / "domain").mkdir(parents=True)
    (root / "state").mkdir(parents=True)
    (root / "constitution" / "immutable_paths.yaml").write_text(IMMUTABLE_PATHS, encoding="utf-8")
    (root / "constitution" / "protected_symbols.yaml").write_text(PROTECTED_SYMBOLS, encoding="utf-8")
    (root / "constitution" / "evaluation_contract.yaml").write_text(EVALUATION_CONTRACT, encoding="utf-8")
    (root / "policies" / "global_policy.yaml").write_text(GLOBAL_POLICY, encoding="utf-8")
    (root / "policies" / "domain" / "ai_ilt.yaml").write_text(DOMAIN_POLICY, encoding="utf-8")
    (root / "policies" / "approval_policy.yaml").write_text(APPROVAL_POLICY, encoding="utf-8")
    (root / "policies" / "experiment_policy.yaml").write_text(EXPERIMENT_POLICY, encoding="utf-8")
    return root


@pytest.fixture
def tmp_domain(tmp_path: Path) -> Path:
    """创建最小领域仓库（lithobench 结构）。"""
    root = tmp_path / "lithobench-main"
    (root / "lithobench").mkdir(parents=True)
    (root / "config").mkdir(parents=True)
    (root / "dev").mkdir(parents=True)
    (root / "lithobench" / "evaluate.py").write_text(EVALUATE_PY, encoding="utf-8")
    (root / "lithobench" / "model.py").write_text("class ModelILT:\n    def evaluate(self, targets):\n        return None\n", encoding="utf-8")
    (root / "config" / "lithosimple.txt").write_text("KernelNum 24\nTargetDensity 0.225\n", encoding="utf-8")
    (root / "dev" / "KAUNetILT.py").write_text("class KAUNetILT:\n    pass\n", encoding="utf-8")
    return root


@pytest.fixture
def git_tmp_domain(tmp_domain: Path) -> Path:
    """带 baseline commit 的最小领域 git 仓库（lithobench 结构，默认分支 main）。"""
    subprocess.run(["git", "-C", str(tmp_domain), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(tmp_domain), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(tmp_domain), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(tmp_domain), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_domain), "commit", "-q", "-m", "baseline"], check=True)
    return tmp_domain
