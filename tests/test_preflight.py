"""M4 preflight 测试 (PRD §6 M4)。"""

from orchestration.preflight import Preflight
from orchestration.schema import ExperimentPlan


def plan(**overrides) -> ExperimentPlan:
    base = {
        "experiment_id": "EXP-0042",
        "goal_id": "GOAL-ILT-001",
        "type": "LOSS_CHANGE",
        "risk_level": "L2",
        "changes": {"loss.weight": 0.1},
        "changed_files": ["losses/corner_loss.py"],
        "hypothesis": "corner-aware loss",
    }
    base.update(overrides)
    return ExperimentPlan.model_validate(base)


def preflight(tmp_framework, tmp_domain, **kw):
    return Preflight(tmp_framework, domain_repo_root=tmp_domain, **kw)


def test_immutable_paths_reject(tmp_framework, tmp_domain):
    pf = preflight(tmp_framework, tmp_domain)
    report = pf.run(plan(), changed_files=["lithobench/evaluate.py"])
    assert report["status"] == "FAILED"
    assert report["approved_to_run"] is False
    immutable = [c for c in report["checks"] if c["name"] == "immutable_paths"][0]
    assert immutable["status"] == "FAIL"


def test_editable_paths_pass(tmp_framework, tmp_domain):
    pf = preflight(tmp_framework, tmp_domain)
    report = pf.run(plan(), changed_files=["dev/KAUNetILT.py"], config={"seed": 2026})
    assert report["status"] == "PASSED"
    assert report["approved_to_run"] is True


def test_protected_symbols_baseline_then_change(tmp_framework, tmp_domain):
    pf = preflight(tmp_framework, tmp_domain)
    # 首轮：记录符号基线
    r1 = pf.run(plan(), changed_files=["dev/KAUNetILT.py"])
    assert r1["status"] == "PASSED"

    # 修改受保护函数 → 第二轮 FAIL
    ev = tmp_domain / "lithobench" / "evaluate.py"
    ev.write_text("def evalRaw(masksInit, targets):\n    return [9.0], [9.0], [9.0]\n", encoding="utf-8")
    pf2 = preflight(tmp_framework, tmp_domain)
    r2 = pf2.run(plan(), changed_files=["dev/KAUNetILT.py"])
    ps = [c for c in r2["checks"] if c["name"] == "protected_symbols"][0]
    assert ps["status"] == "FAIL"


def test_config_schema_injected(tmp_framework, tmp_domain):
    def validator(changes):
        if "bad_param" in changes:
            return False, ["bad_param 不在白名单"]
        return True, []

    pf = preflight(tmp_framework, tmp_domain, config_validator=validator)
    ok = pf.run(plan(), changed_files=["dev/KAUNetILT.py"], config={"seed": 1})
    assert ok["status"] == "PASSED"
    bad = pf.run(plan(changes={"bad_param": 1}), changed_files=["dev/KAUNetILT.py"], config={"seed": 1})
    assert bad["status"] == "FAILED"
    cs = [c for c in bad["checks"] if c["name"] == "config_schema"][0]
    assert cs["status"] == "FAIL"


def test_manifest_drift_detected(tmp_framework, tmp_domain):
    pf = preflight(tmp_framework, tmp_domain)
    r1 = pf.run(plan(), changed_files=["dev/KAUNetILT.py"])
    assert r1["status"] == "PASSED"
    # 修改评测契约文件（config/lithosimple.txt）→ manifest hash 变化
    (tmp_domain / "config" / "lithosimple.txt").write_text(
        "KernelNum 99\nTargetDensity 0.225\n", encoding="utf-8"
    )
    pf2 = preflight(tmp_framework, tmp_domain)
    r2 = pf2.run(plan(), changed_files=["dev/KAUNetILT.py"])
    man = [c for c in r2["checks"] if c["name"] == "constitution_manifest"][0]
    assert man["status"] == "FAIL"
    assert "CONSTITUTION_DRIFT" in man["detail"]


def test_seed_warn_when_missing(tmp_framework, tmp_domain):
    pf = preflight(tmp_framework, tmp_domain)
    report = pf.run(plan(), changed_files=["dev/KAUNetILT.py"])
    seed = [c for c in report["checks"] if c["name"] == "seed_recorded"][0]
    assert seed["status"] == "WARN"
    assert report["status"] == "PASSED"  # WARN 不阻止


def test_environment_snapshot_recorded(tmp_framework, tmp_domain):
    pf = preflight(tmp_framework, tmp_domain)
    pf.run(plan(), changed_files=["dev/KAUNetILT.py"])
    assert "python" in pf.env_snapshot
    assert "torch" in pf.env_snapshot
