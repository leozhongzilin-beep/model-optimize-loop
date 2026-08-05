# Loop 模拟验证实验 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用 pytest 集成测试验证 loop 编排链是否符合预期——训练全部由假脚本模拟，逐环节断言下一环节正确执行，直到第 3 轮 `LOAD_CONTEXT` 成功启动（循环跑通 2 轮）。

**Architecture:** 测试侧 `RoundDriver`（`tests/loop_harness.py`）把「preflight→runner(假脚本)→metric_parser→registry→decision_engine→state_manager→context_builder」封装为可调用单元；agent 推理步骤由测试提供 plan 作替身。唯一生产改动是 `StateManager.apply_decision()`（补上协议第 18 步 UPDATE_STATE 的缺口）。全部写入钉死临时树 + 真实框架目录快照断言，保证对真实框架零副作用。

**Tech Stack:** Python 3 + pytest + pydantic（`orchestration/schema.py`）。假脚本被真实 subprocess 执行，打印 LithoBench 标准评测行，被 `domain_adapters/ai_ilt/metric_parser.py::parse_stdout` 真实解析。

**Spec:** `docs/superpowers/specs/2026-08-05-loop-simulation-verification-design.md`（commit `115fbf3`）

## Global Constraints

- **唯一生产改动**：`orchestration/state_manager.py` 新增 `apply_decision` 方法；其余全部新增/修改在 `tests/`。
- **禁止修改**：`constitution/**`、`schemas/**`、`policies/**`、`state/research_goal.json`、`registry/events.jsonl`（指真实框架仓库根下）。
- **零副作用**：测试必须使用 `tmp_framework`/`tmp_domain` fixture；任何写入显式钉死临时树（`Registry(tmp_framework/"registry")`、`StateManager(tmp_framework/"state")`、`learn(experience_file=tmp_framework/"memory"/"experience.jsonl")`）。真实框架 `state/ registry/ memory/ logs/` 由 `assert_framework_untouched` fixture 快照断言逐字节不变。
- **指标契约**：假脚本必须打印 LithoBench 标准行 `[Initialized]: L2 <int>; PVBand <int>; EPE <float>; Runtime: 0.42s; Shots: 10`，否则 `parse_stdout` 返回 None → runner 状态 INVALID。
- **指标参数**：EPE minimize，`min_improvement=0.02`；goal baseline `{EPE: 10.4, L2: 42364, PVB: 44715}`。
- **决策路径**：两轮固定 `HYPERPARAMETER_SEARCH`（risk L1，单 seed 不触发 RUN_CONFIRMATION，决策保持干净）。
- **状态机语义**：`iterations_used` 每轮 +1（成败都算）；`no_improvement_rounds` KEEP_AS_BEST 归零、否则 +1；`best_run` 仅 KEEP_AS_BEST 更新。
- 代码风格：类型注解、black 格式、无 `print()`（测试辅助除外）。

---

### Task 1: `StateManager.apply_decision()` + 单元测试

**Files:**
- Modify: `orchestration/state_manager.py`（新增 `apply_decision` 方法）
- Test: `tests/test_state_manager.py`（追加 6 个测试）

**Interfaces:**
- Consumes: `orchestration.schema` 的 `BestRun`、`Decision`、`ResearchGoal`、`ResearchState`；`orchestration._common.load_json/write_json`（已导入）。
- Produces: `StateManager.apply_decision(decision: Decision, result: dict[str, float], goal: ResearchGoal, duration_s: float = 0.0, single_seed: bool = False) -> ResearchState`。Task 2 的 `RoundDriver.run_one_round` 调用它。

- [ ] **Step 1: 写失败测试**

在 `tests/test_state_manager.py` 末尾追加（文件已 `import pytest`、已 `from orchestration.state_manager import StateManager`）：

```python
def _goal():
    from orchestration.schema import ResearchGoal
    return ResearchGoal(
        goal_id="GOAL-ILT-001",
        primary_metric={"name": "EPE", "direction": "minimize", "target": None, "min_improvement": 0.02},
    )


def _decision(exp_id, decision):
    from orchestration.schema import Decision
    return Decision(experiment_id=exp_id, decision=decision, reason="r", evidence=["e"])


def test_apply_decision_keep_as_best_updates_state(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    d = _decision("EXP-0001", "KEEP_AS_BEST")
    state = sm.apply_decision(d, {"EPE": 9.8, "L2": 10000.0, "PVB": 200.0}, _goal(),
                              duration_s=0.5, single_seed=True)
    assert state.iterations_used == 1
    assert state.no_improvement_rounds == 0
    assert state.best_run.experiment_id == "EXP-0001"
    assert state.best_run.metrics["EPE"] == 9.8
    assert state.best_run.single_seed is True
    assert state.gpu_hours_used == pytest.approx(0.5 / 3600)
    assert state.current_experiment_id == "EXP-0001"
    assert state.last_decision["decision"] == "KEEP_AS_BEST"


def test_apply_decision_reject_increments_no_improvement(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    d = _decision("EXP-0002", "REJECT")
    state = sm.apply_decision(d, {"EPE": 9.9, "L2": 10000.0, "PVB": 200.0}, _goal())
    assert state.iterations_used == 1
    assert state.no_improvement_rounds == 1
    assert state.best_run is None
    state = sm.apply_decision(d, {"EPE": 10.0, "L2": 10000.0, "PVB": 200.0}, _goal())
    assert state.no_improvement_rounds == 2


def test_apply_decision_rollback_increments_and_no_best(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    d = _decision("EXP-0003", "ROLLBACK")
    state = sm.apply_decision(d, {"EPE": 11.0, "L2": 10000.0, "PVB": 200.0}, _goal())
    assert state.iterations_used == 1
    assert state.no_improvement_rounds == 1
    assert state.best_run is None


def test_apply_decision_keep_resets_no_improvement(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    sm.apply_decision(_decision("EXP-0004", "REJECT"), {"EPE": 10.0, "L2": 1.0, "PVB": 1.0}, _goal())
    state = sm.apply_decision(_decision("EXP-0005", "KEEP_AS_BEST"), {"EPE": 9.0, "L2": 1.0, "PVB": 1.0}, _goal())
    assert state.no_improvement_rounds == 0
    assert state.best_run.experiment_id == "EXP-0005"


def test_apply_decision_filters_non_scalar_metrics(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-ILT-001"))
    d = _decision("EXP-0006", "KEEP_AS_BEST")
    state = sm.apply_decision(d, {"EPE": 9.8, "per_testcase": [{"EPE": 9.8}], "finetuned": None}, _goal())
    assert "per_testcase" not in state.best_run.metrics
    assert state.best_run.metrics["EPE"] == 9.8


def test_apply_decision_goal_mismatch_rejected(tmp_path):
    from orchestration.schema import ResearchState
    sm = StateManager(tmp_path)
    sm.save_state(ResearchState(goal_id="GOAL-OTHER"))
    with pytest.raises(ValueError):
        sm.apply_decision(_decision("EXP-0007", "KEEP_AS_BEST"), {"EPE": 9.8}, _goal())
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_state_manager.py::test_apply_decision_keep_as_best_updates_state -v`
Expected: FAIL with `AttributeError: 'StateManager' object has no attribute 'apply_decision'`（RED：暴露 UPDATE_STATE 缺口）。

- [ ] **Step 3: 实现 `apply_decision`**

修改 `orchestration/state_manager.py`：

在文件顶部导入区（当前 `from orchestration.schema import ResearchState, utcnow_iso`）改为：

```python
from orchestration._common import load_json, write_json
from orchestration.schema import BestRun, Decision, ResearchGoal, ResearchState, utcnow_iso
```

在 `class StateManager` 内、`remove_blacklist` 之后（`blacklist_matches` 之前）新增方法：

```python
    def apply_decision(
        self,
        decision: Decision,
        result: dict[str, float],
        goal: ResearchGoal,
        duration_s: float = 0.0,
        single_seed: bool = False,
    ) -> ResearchState:
        """决策后推进 research_state.json（协议第 18 步 UPDATE_STATE）。

        - iterations_used: 每轮 +1（成败都算，消耗轮次/预算）
        - gpu_hours_used: 累加 duration_s / 3600
        - best_run: 仅 KEEP_AS_BEST 更新（metrics 只存标量）
        - no_improvement_rounds: KEEP_AS_BEST 归零，否则 +1（与 registry 连续非 KEEP 语义一致）
        - current_experiment_id / last_decision: 每轮更新
        """
        state = self.load_state()
        if state.goal_id and state.goal_id != goal.goal_id:
            raise ValueError(f"goal 不匹配: state={state.goal_id} != goal={goal.goal_id}")
        state.iterations_used += 1
        state.gpu_hours_used += duration_s / 3600.0
        if decision.decision == "KEEP_AS_BEST":
            state.best_run = BestRun(
                experiment_id=decision.experiment_id,
                metrics={
                    k: v for k, v in result.items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                },
                single_seed=single_seed,
            )
        state.no_improvement_rounds = (
            0 if decision.decision == "KEEP_AS_BEST" else state.no_improvement_rounds + 1
        )
        state.current_experiment_id = decision.experiment_id
        state.last_decision = decision.model_dump(mode="json")
        self.save_state(state)
        return state
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_state_manager.py -v`
Expected: 全部 PASS（含原有 10 个测试 + 新增 6 个）。

- [ ] **Step 5: 提交**

```bash
git add orchestration/state_manager.py tests/test_state_manager.py
git commit -m "feat: add StateManager.apply_decision to advance loop state

协议第 18 步 UPDATE_STATE 此前无实现：best_run/iterations_used/
no_improvement_rounds/current_experiment_id 只被读取、从无处写回
research_state.json。补上决策后状态推进，供 loop 模拟验证测试使用。

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 2: `tests/loop_harness.py`（RoundDriver + 假脚本 + 快照 fixture）

**Files:**
- Create: `tests/loop_harness.py`
- Test: `tests/test_loop_rounds.py`（仅一个冒烟测试，验证假脚本→Runner→parse_stdout 边界）

**Interfaces:**
- Consumes: Task 1 的 `StateManager.apply_decision`；既有模块 `ApprovalGate`、`PolicyEngine`、`Preflight`、`Runner`、`Registry`、`ContextBuilder`、`RollbackExecutor`、`evaluate`、`evaluate_stop`、`learn`、`parse_stdout`、schema 模型。
- Produces: `make_goal(max_iterations=20, no_improvement_rounds=3) -> ResearchGoal`；`BASELINE: dict`；`write_fake_train(domain_root: Path) -> Path`；`RoundOutcome` dataclass；`RoundDriver(framework_root, domain_root, goal=make_goal())` 及其 `run_one_round(...)`；pytest fixture `assert_framework_untouched`。Task 3–6 全部消费这些。

- [ ] **Step 1: 写 `tests/loop_harness.py`**

```python
"""Loop 模拟验证实验的测试侧驱动。

把 preflight→runner(假脚本)→metric_parser→registry→decision_engine→
state_manager→context_builder 封装成可调用单元；agent 推理步骤（Observe/
Diagnose/Plan/Hypothesis）由测试提供 plan 作替身。训练全部由假脚本模拟。
所有写入钉死临时树；assert_framework_untouched 保证真实框架零副作用。
"""

from __future__ import annotations

import hashlib
import pytest
from dataclasses import dataclass
from pathlib import Path

from domain_adapters.ai_ilt.metric_parser import parse_stdout
from orchestration.approval_gate import ApprovalGate
from orchestration.context_builder import ContextBuilder
from orchestration.decision_engine import evaluate, evaluate_stop
from orchestration.learn import learn
from orchestration.policy_engine import PolicyEngine
from orchestration.preflight import Preflight
from orchestration.registry import Registry
from orchestration.rollback import RollbackExecutor
from orchestration.runner import Runner
from orchestration.schema import (
    Candidate,
    Decision,
    ExperimentPlan,
    ExperimentRecord,
    ResearchGoal,
    ResearchState,
    RunResult,
    RunSpec,
)
from orchestration.state_manager import StateManager

REPO_ROOT = Path(__file__).resolve().parents[1]

# 真实框架目录 —— 快照监控，保证测试零副作用
WATCHED = [REPO_ROOT / d for d in ("state", "registry", "memory", "logs")]

BASELINE = {"EPE": 10.4, "L2": 42364.0, "PVB": 44715.0}

# 状态机前段：进入本轮 RUN_TRAINING（首轮 IDLE 或上轮 NEXT_LOOP → LOAD_CONTEXT 起步）
FRONT_PATH = [
    ("LOAD_CONTEXT", "VALIDATE_GOAL"),
    ("VALIDATE_GOAL", "SELECT_BASELINE"),
    ("SELECT_BASELINE", "FORM_HYPOTHESIS"),
    ("FORM_HYPOTHESIS", "CREATE_PLAN"),
    ("CREATE_PLAN", "CREATE_WORKSPACE"),
    ("CREATE_WORKSPACE", "APPLY_CHANGES"),
    ("APPLY_CHANGES", "PREFLIGHT_REVIEW"),
    ("PREFLIGHT_REVIEW", "RUN_TRAINING"),
]

# 状态机后段：决策收尾 → NEXT_LOOP
BACK_PATH = [
    ("RUN_EVALUATION", "ANALYZE_RESULTS"),
    ("ANALYZE_RESULTS", "POST_RUN_REVIEW"),
    ("POST_RUN_REVIEW", "DECIDE"),
    ("DECIDE", "WRITE_MEMORY"),
    ("WRITE_MEMORY", "UPDATE_STATE"),
    ("UPDATE_STATE", "NEXT_LOOP"),
]

# 假训练脚本：被真实 subprocess 执行，打印 LithoBench 标准评测行
FAKE_TRAIN_SCRIPT = '''\
import argparse

p = argparse.ArgumentParser()
p.add_argument("--epe", type=float, required=True)
p.add_argument("--l2", type=float, default=10000.0)
p.add_argument("--pvb", type=float, default=200.0)
args = p.parse_args()

print(f"[Initialized]: L2 {args.l2:.0f}; PVBand {args.pvb:.0f}; "
      f"EPE {args.epe}; Runtime: 0.42s; Shots: 10")
'''


def make_goal(*, max_iterations: int = 20, no_improvement_rounds: int = 3) -> ResearchGoal:
    """最小 goal 工厂（无 trade_rules / primary_floor，矩阵不涉及）。"""
    return ResearchGoal.model_validate({
        "goal_id": "GOAL-ILT-001",
        "title": "降低 EPE",
        "domain": "ai_ilt",
        "primary_metric": {"name": "EPE", "direction": "minimize", "target": None, "min_improvement": 0.02},
        "secondary_metrics": [
            {"name": "L2", "direction": "minimize", "max_standalone_regress": 0.10},
            {"name": "PVB", "direction": "minimize", "max_standalone_regress": 0.10},
        ],
        "hard_constraints": [
            {"name": "runtime_ms", "max": 30000},
            {"name": "peak_memory_gb", "max": 22},
        ],
        "constraints": {
            "max_iterations": max_iterations,
            "max_gpu_hours": 120,
            "max_single_run_hours": 12,
        },
        "stop_policy": {"no_improvement_rounds": no_improvement_rounds},
    })


def write_fake_train(domain_root: Path) -> Path:
    """把假训练脚本写入 domain 仓库 dev/（immutable_paths 允许写 **/dev/**）。"""
    p = domain_root / "dev" / "train_fake.py"
    p.write_text(FAKE_TRAIN_SCRIPT, encoding="utf-8")
    return p


@dataclass
class RoundOutcome:
    plan: ExperimentPlan
    result: RunResult
    metrics: dict
    decision: Decision
    state: ResearchState
    bundle: str
    stop: str | None = None


class RoundDriver:
    def __init__(self, framework_root: Path, domain_root: Path, goal: ResearchGoal | None = None):
        self.root = Path(framework_root)
        self.domain = Path(domain_root)
        self.goal = goal or make_goal()
        self.sm = StateManager(self.root / "state")
        self.reg = Registry(self.root / "registry")
        self.cb = ContextBuilder(self.root, domain_repo_root=self.domain)
        self.pf = Preflight(self.root, domain_repo_root=self.domain)
        self.exp_file = self.root / "memory" / "experience.jsonl"

    # ------------------------------------------------------------------ #

    def _enter_run_training(self, experiment_id: str) -> None:
        """从当前状态走到 RUN_TRAINING（首轮 IDLE 或上轮 NEXT_LOOP → 前段路径）。"""
        run = self.sm.restore()
        cur = run["state"] if run else "IDLE"
        if cur == "IDLE":
            self.sm.transition("IDLE", "LOAD_CONTEXT", {"experiment_id": experiment_id})
        elif cur == "NEXT_LOOP":
            self.sm.transition("NEXT_LOOP", "LOAD_CONTEXT", {"experiment_id": experiment_id})
        else:
            raise AssertionError(f"无法从 {cur} 进入新一轮")
        for f, t in FRONT_PATH:
            self.sm.transition(f, t, {"experiment_id": experiment_id})

    def _rebuild_bundle(self, state: ResearchState) -> str:
        md = self.cb.build(goal=self.goal, state=state,
                           recent_experiments=self.reg.recent_experiments(5))
        self.cb.write_bundle(md)
        return md

    def run_one_round(
        self,
        *,
        plan: ExperimentPlan,
        scripted_metrics: dict[str, float],
        baseline: dict[str, float],
        best: dict[str, float] | None = None,
        seed: int = 2026,
    ) -> RoundOutcome:
        # 1. 审批门（L1/HYPERPARAMETER_SEARCH 免审）
        assert ApprovalGate(self.root).check(plan) == "approved"
        # 2. envelope 生效（metric_policy 含主指标）
        env = PolicyEngine(self.root).load(self.goal, risk_level=plan.risk_level)
        assert env.metric_policy["primary"]["name"] == self.goal.primary_metric.name
        # 3. preflight（dev/** 允许写 → 通过）
        report = self.pf.run(plan, changed_files=plan.changed_files, config={"seed": seed})
        assert report["approved_to_run"] is True, report
        # 4. 状态机前段 → RUN_TRAINING
        self._enter_run_training(plan.experiment_id)
        # 5. runner：真实 subprocess 跑假训练脚本，打印脚本化指标
        spec = RunSpec(
            experiment_id=plan.experiment_id,
            workspace=str(self.domain),
            entrypoint="dev/train_fake.py",
            command_args=[
                "--epe", str(scripted_metrics["EPE"]),
                "--l2", str(scripted_metrics.get("L2", 10000.0)),
                "--pvb", str(scripted_metrics.get("PVB", 200.0)),
            ],
            stdout_path=str(self.root / "logs" / f"{plan.experiment_id}.stdout.log"),
            stderr_path=str(self.root / "logs" / f"{plan.experiment_id}.stderr.log"),
        )
        result = Runner(parse_metrics=parse_stdout, registry=self.reg).run(spec)
        assert result.status == "COMPLETED", result.status
        for k, v in scripted_metrics.items():
            assert result.metrics.get(k) == v, f"{k}: {result.metrics.get(k)} != {v}"
        # 6. 状态机 RUN_TRAINING → RUN_EVALUATION
        self.sm.transition("RUN_TRAINING", "RUN_EVALUATION", {"experiment_id": plan.experiment_id})
        # 7. registry 记账
        self.reg.insert_experiment(ExperimentRecord(
            experiment_id=plan.experiment_id, parent_id=plan.parent_run_id,
            goal_id=plan.goal_id, type=plan.type, status=result.status, seed=seed, single_seed=True,
        ))
        self.reg.insert_metrics(plan.experiment_id, result.metrics)
        self.reg.insert_resource_usage(plan.experiment_id, runtime_s=result.duration_s)
        # 8. 决策
        decision = evaluate(
            result=result.metrics, baseline=baseline, goal=self.goal,
            experiment_id=plan.experiment_id, best=best,
            single_seed=True, experiment_type=plan.type,
            risk_level=plan.risk_level, run_status=result.status,
        )
        self.reg.insert_decision(plan.experiment_id, decision.decision, decision.reason,
                                 decision.evidence, hypothesis_outcome=decision.hypothesis_outcome)
        # 9. learn（REJECT/ROLLBACK 由 learn 内部过滤，不记录）
        learn(
            candidate=Candidate(
                experiment_id=plan.experiment_id, parent_run_id=plan.parent_run_id,
                goal_id=plan.goal_id, type=plan.type, risk_level=plan.risk_level,
                changes=plan.changes, description=plan.hypothesis or "",
            ),
            result=result.metrics, baseline=baseline, decision=decision, goal=self.goal,
            registry=self.reg, experience_file=self.exp_file,
        )
        # 10. UPDATE_STATE（协议 18 步）
        state = self.sm.apply_decision(decision, result.metrics, self.goal,
                                       duration_s=result.duration_s, single_seed=True)
        # 11. 循环级终止判定
        stop = evaluate_stop(
            goal=self.goal, result=result.metrics,
            iterations_used=state.iterations_used,
            gpu_hours_used=state.gpu_hours_used,
            no_improvement_rounds=state.no_improvement_rounds,
        )
        if stop is not None:
            return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                                decision=decision, state=state,
                                bundle=self._rebuild_bundle(state), stop=stop)
        # 12. ROLLBACK 分支（RollbackExecutor 自管状态机 → IDLE）
        if decision.decision == "ROLLBACK":
            rpt = RollbackExecutor(self.root, domain_repo_root=self.domain).execute(
                experiment_id=plan.experiment_id, reason=decision.reason, mode="inplace",
                changed_files=plan.changed_files, registry=self.reg, state_manager=self.sm,
                from_state="RUN_EVALUATION",
            )
            assert rpt["status"] == "ROLLED_BACK", rpt
            state = self.sm.load_state()
            return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                                decision=decision, state=state,
                                bundle=self._rebuild_bundle(state))
        # 13. 后段机械路径 → NEXT_LOOP
        for f, t in BACK_PATH:
            self.sm.transition(f, t, {"experiment_id": plan.experiment_id})
        assert self.sm.restore()["state"] == "NEXT_LOOP"
        return RoundOutcome(plan=plan, result=result, metrics=result.metrics,
                            decision=decision, state=state,
                            bundle=self._rebuild_bundle(state))


# --------------------------------------------------------------------------- #
# 副作用防护 fixture：真实框架 state/registry/memory/logs 快照逐字节不变
# --------------------------------------------------------------------------- #


def _snapshot(paths: list[Path]) -> dict[str, str]:
    snap: dict[str, str] = {}
    for base in paths:
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                snap[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


@pytest.fixture
def assert_framework_untouched():
    """测试前后对比真实框架目录。任何意外写入 → 断言失败。"""
    before = _snapshot(WATCHED)
    yield
    after = _snapshot(WATCHED)
    changed = sorted(set(before) ^ set(after))
    common = [p for p in set(before) & set(after) if before[p] != after[p]]
    assert before == after, (
        "loop 验证实验污染了真实框架目录！"
        f" 新增/删除: {changed} 内容变化: {common}"
    )
```

- [ ] **Step 2: 写假脚本→runner→parser 冒烟测试**

创建 `tests/test_loop_rounds.py`：

```python
"""Loop 模拟验证：两轮循环 + 路径矩阵。训练全部由假脚本模拟，逐环节断言。"""

from orchestration.registry import Registry
from orchestration.runner import Runner
from orchestration.schema import RunSpec
from domain_adapters.ai_ilt.metric_parser import parse_stdout
from tests.loop_harness import write_fake_train


def test_fake_train_parses_metrics(tmp_framework, tmp_domain):
    """假脚本被真实 subprocess 执行 → parse_stdout 解析出脚本化指标。"""
    write_fake_train(tmp_domain)
    reg = Registry(tmp_framework / "registry")
    spec = RunSpec(
        experiment_id="EXP-SMOKE", workspace=str(tmp_domain), entrypoint="dev/train_fake.py",
        command_args=["--epe", "9.8", "--l2", "42364", "--pvb", "44715"],
        stdout_path=str(tmp_framework / "logs" / "smoke.stdout.log"),
        stderr_path=str(tmp_framework / "logs" / "smoke.stderr.log"),
    )
    result = Runner(parse_metrics=parse_stdout, registry=reg).run(spec)
    assert result.status == "COMPLETED"
    assert result.metrics["EPE"] == 9.8
    assert result.metrics["L2"] == 42364.0
    assert result.metrics["PVB"] == 44715.0
    assert result.metrics["runtime_s"] == 0.42
```

- [ ] **Step 3: 跑冒烟测试**

Run: `python -m pytest tests/test_loop_rounds.py::test_fake_train_parses_metrics -v`
Expected: PASS（假脚本→Runner→parse_stdout 边界打通）。

- [ ] **Step 4: 提交**

```bash
git add tests/loop_harness.py tests/test_loop_rounds.py
git commit -m "test: add RoundDriver harness + fake training script

测试侧驱动封装 preflight→runner(假脚本)→parser→registry→decision→
state→bundle 机械链；assert_framework_untouched 快照真实框架目录保证
零副作用。冒烟测试验证假脚本被真实 subprocess 执行并解析。

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 3: 主用例——两轮 KEEP_AS_BEST + 第 3 轮循环启动

**Files:**
- Modify: `tests/test_loop_rounds.py`（追加主用例）

**Interfaces:**
- Consumes: Task 2 的 `RoundDriver`、`BASELINE`、`write_fake_train`、`assert_framework_untouched`；`orchestration.schema.ExperimentPlan`。
- Produces: 共享的 `_plan()` plan 工厂（Task 4–6 复用）。

- [ ] **Step 1: 追加主用例**

在 `tests/test_loop_rounds.py` 末尾追加：

```python
from orchestration.schema import ExperimentPlan
from tests.loop_harness import BASELINE, RoundDriver, assert_framework_untouched, write_fake_train


def _plan(exp_id, parent, change):
    return ExperimentPlan(
        experiment_id=exp_id, parent_run_id=parent, goal_id="GOAL-ILT-001",
        type="HYPERPARAMETER_SEARCH", risk_level="L1",
        changes=change, changed_files=["dev/KAUNetILT.py"],
        hypothesis=f"调整 {list(change)[0]}",
    )


class TestTwoRoundKeepBestCycle:
    def test_two_rounds_keep_best_then_cycle(self, tmp_framework, tmp_domain, assert_framework_untouched):
        write_fake_train(tmp_domain)
        driver = RoundDriver(tmp_framework, tmp_domain)
        # 第 1 轮：EPE 10.4 -> 9.8（rel +5.8% >= 2%）→ KEEP_AS_BEST
        r1 = driver.run_one_round(plan=_plan("EXP-R1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r1.decision.decision == "KEEP_AS_BEST"
        assert r1.state.best_run is not None and r1.state.best_run.experiment_id == "EXP-R1"
        assert r1.state.iterations_used == 1
        assert driver.sm.restore()["state"] == "NEXT_LOOP"
        assert "EXP-R1" in r1.bundle
        # 第 2 轮：EPE 9.8 -> 9.5（rel +3.1% >= 2%）→ KEEP_AS_BEST，顶掉 round1
        r2 = driver.run_one_round(plan=_plan("EXP-R2", "EXP-R1", {"lr": 0.002}),
                                  scripted_metrics={"EPE": 9.5, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=r1.metrics, best=r1.metrics)
        assert r2.decision.decision == "KEEP_AS_BEST"
        assert r2.state.best_run.experiment_id == "EXP-R2"
        assert r2.state.iterations_used == 2
        assert r2.stop is None
        assert driver.sm.restore()["state"] == "NEXT_LOOP"
        assert "EXP-R2" in r2.bundle
        # 第 3 轮 LOAD_CONTEXT 启动（循环跑通）
        driver.sm.transition("NEXT_LOOP", "LOAD_CONTEXT", {"experiment_id": None})
        assert driver.sm.restore()["state"] == "LOAD_CONTEXT"
        # 审计链完整：2 实验 / 2 决策 / events 含 2 条 runner
        assert driver.reg.get_experiment("EXP-R1")["status"] == "COMPLETED"
        assert len(driver.reg.decision_history("EXP-R2")) == 1
        events = (tmp_framework / "registry" / "events.jsonl").read_text(encoding="utf-8")
        assert events.count('"role": "runner"') == 2
```

- [ ] **Step 2: 跑主用例**

Run: `python -m pytest tests/test_loop_rounds.py::TestTwoRoundKeepBestCycle -v`
Expected: PASS。若失败，先检查 `assert_framework_untouched` 是否误报（真实框架目录不应有任何变化）以及各环节断言信息。

- [ ] **Step 3: 提交**

```bash
git add tests/test_loop_rounds.py
git commit -m "test: add two-round keep-best loop cycle verification

round1/round2 均为 KEEP_AS_BEST，验证 best_run 逐轮更新、iterations 计数、
bundle 重生成反映上轮结果、审计链完整，以及第 3 轮 LOAD_CONTEXT 成功启动。

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 4: REJECT 路径矩阵用例

**Files:**
- Modify: `tests/test_loop_rounds.py`（追加 REJECT 用例）

**Interfaces:**
- Consumes: Task 3 的 `_plan()`；Task 2 的 `RoundDriver`、`BASELINE`、`assert_framework_untouched`、`write_fake_train`。

- [ ] **Step 1: 追加 REJECT 用例**

在 `tests/test_loop_rounds.py` 末尾追加：

```python
class TestRejectPath:
    def test_round2_no_improvement_reject_then_cycle(self, tmp_framework, tmp_domain, assert_framework_untouched):
        write_fake_train(tmp_domain)
        driver = RoundDriver(tmp_framework, tmp_domain)
        r1 = driver.run_one_round(plan=_plan("EXP-R1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r1.decision.decision == "KEEP_AS_BEST"
        # 第 2 轮：EPE 9.8 -> 9.9（rel -1.0%，> -2% 不明确恶化）→ REJECT
        r2 = driver.run_one_round(plan=_plan("EXP-R2", "EXP-R1", {"lr": 0.003}),
                                  scripted_metrics={"EPE": 9.9, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=r1.metrics, best=r1.metrics)
        assert r2.decision.decision == "REJECT"
        assert r2.decision.reason == "no_improvement_or_trade"
        assert r2.state.no_improvement_rounds == 1
        assert r2.state.best_run.experiment_id == "EXP-R1"   # best 保持 round1
        assert driver.sm.restore()["state"] == "NEXT_LOOP"
        # 第 3 轮仍启动
        driver.sm.transition("NEXT_LOOP", "LOAD_CONTEXT", {"experiment_id": None})
        assert driver.sm.restore()["state"] == "LOAD_CONTEXT"
```

- [ ] **Step 2: 跑 REJECT 用例**

Run: `python -m pytest tests/test_loop_rounds.py::TestRejectPath -v`
Expected: PASS。

- [ ] **Step 3: 提交**

```bash
git add tests/test_loop_rounds.py
git commit -m "test: add reject path (no improvement) loop verification

round2 无改善（rel -1%）→ REJECT，no_improvement_rounds=1、best 保持
round1，第 3 轮仍正常启动。

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 5: ROLLBACK 路径矩阵用例

**Files:**
- Modify: `tests/test_loop_rounds.py`（追加 ROLLBACK 用例）
- 说明：需 `git init` `tmp_domain` + baseline commit（RollbackExecutor 用 `git checkout HEAD` 撤销）

**Interfaces:**
- Consumes: Task 3 的 `_plan()`；Task 2 的 `RoundDriver`、`BASELINE`、`assert_framework_untouched`、`write_fake_train`；`subprocess`。

- [ ] **Step 1: 追加 ROLLBACK 用例**

在 `tests/test_loop_rounds.py` 末尾追加：

```python
import subprocess


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


class TestRollbackPath:
    def test_round2_regression_rollback_then_idle_restart(self, tmp_framework, tmp_domain, assert_framework_untouched):
        _git(tmp_domain, "init", "-q")
        _git(tmp_domain, "config", "user.email", "t@t")
        _git(tmp_domain, "config", "user.name", "t")
        _git(tmp_domain, "add", ".")
        _git(tmp_domain, "commit", "-q", "-m", "baseline")
        target = tmp_domain / "dev" / "KAUNetILT.py"
        target.write_text("class KAUNetILT:\n    pass\n# changed\n", encoding="utf-8")  # 未提交改动
        write_fake_train(tmp_domain)
        driver = RoundDriver(tmp_framework, tmp_domain)
        r1 = driver.run_one_round(plan=_plan("EXP-R1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r1.decision.decision == "KEEP_AS_BEST"
        # 第 2 轮：EPE 9.8 -> 11.0（rel -12% <= -2%）→ ROLLBACK
        r2 = driver.run_one_round(plan=_plan("EXP-R2", "EXP-R1", {"lr": 0.9}),
                                  scripted_metrics={"EPE": 11.0, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=r1.metrics, best=r1.metrics)
        assert r2.decision.decision == "ROLLBACK"
        assert "regressed" in r2.decision.reason
        # 改动已撤销（git checkout HEAD）
        reverted = target.read_text(encoding="utf-8")
        assert "class KAUNetILT:" in reverted and "# changed" not in reverted
        # 状态回 IDLE + best 保持 round1
        assert driver.sm.restore()["state"] == "IDLE"
        assert r2.state.best_run.experiment_id == "EXP-R1"
        # learn 不记录 ROLLBACK
        exp_lines = (tmp_framework / "memory" / "experience.jsonl").read_text(encoding="utf-8").splitlines()
        assert all("EXP-R2" not in line for line in exp_lines)
        # IDLE 可重启新一轮
        r3 = driver.run_one_round(plan=_plan("EXP-R3", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.3, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=r1.metrics)
        assert r3.decision.decision == "KEEP_AS_BEST"
```

- [ ] **Step 2: 跑 ROLLBACK 用例**

Run: `python -m pytest tests/test_loop_rounds.py::TestRollbackPath -v`
Expected: PASS。若 ROLLBACK 分支失败，检查 `RollbackExecutor` 的 `changed_files` 是否只含 `dev/KAUNetILT.py`（不含假脚本 `dev/train_fake.py`，它保持 untracked 不参与回滚）。

- [ ] **Step 3: 提交**

```bash
git add tests/test_loop_rounds.py
git commit -m "test: add rollback path (regression) loop verification

round2 明确恶化（rel -12%）→ ROLLBACK，RollbackExecutor 撤销 git 改动、
状态回 IDLE、learn 不记录；IDLE 可重启新一轮。

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 6: STOP 路径矩阵用例

**Files:**
- Modify: `tests/test_loop_rounds.py`（追加 STOP 用例）

**Interfaces:**
- Consumes: Task 3 的 `_plan()`；Task 2 的 `RoundDriver`、`BASELINE`、`assert_framework_untouched`、`write_fake_train`、`make_goal`；`pytest`。

- [ ] **Step 1: 追加 STOP 用例**

在 `tests/test_loop_rounds.py` 末尾追加：

```python
from tests.loop_harness import make_goal


class TestStopPath:
    def test_stop_when_iteration_budget_exhausted(self, tmp_framework, tmp_domain, assert_framework_untouched):
        write_fake_train(tmp_domain)
        goal = make_goal(max_iterations=2)
        driver = RoundDriver(tmp_framework, tmp_domain, goal=goal)
        r1 = driver.run_one_round(plan=_plan("EXP-R1", None, {"lr": 0.001}),
                                  scripted_metrics={"EPE": 9.8, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=BASELINE, best=None)
        assert r1.decision.decision == "KEEP_AS_BEST"
        assert r1.stop is None
        # 第 2 轮：预算耗尽（max_iterations=2）→ STOP
        r2 = driver.run_one_round(plan=_plan("EXP-R2", "EXP-R1", {"lr": 0.002}),
                                  scripted_metrics={"EPE": 9.5, "L2": 42364.0, "PVB": 44715.0},
                                  baseline=r1.metrics, best=r1.metrics)
        assert r2.stop == "STOP_BUDGET_EXHAUSTED"
        assert r2.state.iterations_used == 2
        # 循环停止：不在 NEXT_LOOP，无法进入第 3 轮
        assert driver.sm.restore()["state"] != "NEXT_LOOP"
        with pytest.raises(AssertionError):
            driver.run_one_round(plan=_plan("EXP-R3", "EXP-R2", {"lr": 0.003}),
                                 scripted_metrics={"EPE": 9.3, "L2": 42364.0, "PVB": 44715.0},
                                 baseline=r2.metrics, best=r2.metrics)
```

- [ ] **Step 2: 跑 STOP 用例**

Run: `python -m pytest tests/test_loop_rounds.py::TestStopPath -v`
Expected: PASS。

- [ ] **Step 3: 提交**

```bash
git add tests/test_loop_rounds.py
git commit -m "test: add stop path (budget exhausted) loop verification

max_iterations=2 时第 2 轮后 evaluate_stop 返回 STOP_BUDGET_EXHAUSTED，
循环停止、不再进入第 3 轮。

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 7: 全量回归 + 副作用确认

**Files:**
- Modify: 无（仅验证）

- [ ] **Step 1: 跑全量测试**

Run: `python -m pytest tests/ -v`
Expected: 全部 PASS（原 168 + 冒烟 + 主用例 + REJECT + ROLLBACK + STOP + 6 个 apply_decision 单测 ≈ 182）。

- [ ] **Step 2: 确认真实框架零副作用**

Run: `git status --porcelain state/ registry/ memory/ logs/`
Expected: 无输出（这些目录在测试后无任何新增/修改）。若 `memory/experience.jsonl` 或 `registry/events.jsonl` 出现改动，说明某处路径钉死不彻底，回查 RoundDriver 所有写入是否显式传 `tmp_framework` 路径。

- [ ] **Step 3: 覆盖率抽查（可选）**

Run: `python -m pytest tests/test_state_manager.py tests/test_loop_rounds.py --cov=orchestration.state_manager --cov=orchestration.runner --cov=orchestration.decision_engine --cov-report=term-missing`
Expected: 新代码（`apply_decision`）有单测 + 集成覆盖；runner/decision_engine 已有较高覆盖。

- [ ] **Step 4: 提交计划文档**

```bash
git add docs/superpowers/plans/2026-08-05-loop-simulation-verification.md
git commit -m "docs: add loop simulation verification implementation plan

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

## Self-Review 对照

| Spec 需求 | Plan 任务 |
|---|---|
| §2 交付物：apply_decision | Task 1 |
| §2 交付物：loop_harness.py | Task 2 |
| §2 交付物：test_loop_rounds.py 主用例 | Task 3 |
| §3 逐环节断言链路（parser→registry→decision→state→bundle→状态机→第 3 轮） | Task 2 step 5 内嵌断言 + Task 3 断言清单 |
| §4/§5 apply_decision 语义（iterations +1、no_improvement、best_run 仅 KEEP、goal 一致性） | Task 1 单测全覆盖 |
| §6 假脚本参数化（command_args 换指标，不重写文件） | Task 2 `FAKE_TRAIN_SCRIPT` + `RunSpec.command_args` |
| §7 场景矩阵（主用例 / REJECT / ROLLBACK / STOP） | Task 3 / 4 / 5 / 6 |
| §8 副作用防护（临时树钉死 + 快照断言） | Task 2 `assert_framework_untouched` + Task 7 Step 2 |
| §10 测试卫生（tmp 隔离、ROLLBACK git init） | Task 5 `_git` setup |
| §11 实施顺序 | Task 1→7 顺序一致 |
