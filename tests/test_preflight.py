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


# --------------------------------------------------------------------------- #
# M4: diagnosability 契约（每 epoch 聚合行 + best checkpoint = 硬性准入）
# --------------------------------------------------------------------------- #

CONFORMANT_TRAIN = '''\
import torch


def train(model, loader, epochs=10):
    optimizer = torch.optim.Adam(model.parameters())
    for epoch in range(epochs):
        model.train()
        loss = model(loader)
        metrics = {"L2": loss.item(), "PVB": 20.0, "EPE": 5.0}
        print(f"[Epoch {epoch}]: L2 {metrics['L2']:.0f}; PVBand {metrics['PVB']:.0f}; EPE {metrics['EPE']:.1f}")
        optimizer.step()
    torch.save(model.state_dict(), "best_model.pt")
'''

NON_CONFORMANT_TRAIN = '''\
import torch


def train(model, loader, epochs=10):
    optimizer = torch.optim.Adam(model.parameters())
    for epoch in range(epochs):
        model.train()
        loss = model(loader)
        optimizer.step()
    torch.save(model.state_dict(), "last_model.pt")
'''


def _train_plan(entrypoint: str, **overrides) -> ExperimentPlan:
    base = {
        "experiment_id": "EXP-0042",
        "goal_id": "GOAL-ILT-001",
        "type": "TRAINING_STRATEGY_CHANGE",
        "risk_level": "L2",
        "changes": {"entrypoint": entrypoint},
        "changed_files": [entrypoint],
        "hypothesis": "调整训练策略",
    }
    base.update(overrides)
    return ExperimentPlan.model_validate(base)


def test_diagnosability_conformant_passes(tmp_framework, tmp_domain):
    (tmp_domain / "dev" / "train_custom.py").write_text(CONFORMANT_TRAIN, encoding="utf-8")
    report = preflight(tmp_framework, tmp_domain).run(
        _train_plan("dev/train_custom.py"), config={"seed": 2026}
    )
    check = [c for c in report["checks"] if c["name"] == "diagnosability"][0]
    assert check["status"] == "PASS"
    assert report["status"] == "PASSED"


def test_diagnosability_missing_contract_fails(tmp_framework, tmp_domain):
    # 缺每 epoch 打印（无 [Epoch] 行）+ 缺 best checkpoint（last_model.pt）→ FAIL
    (tmp_domain / "dev" / "train_bad.py").write_text(NON_CONFORMANT_TRAIN, encoding="utf-8")
    report = preflight(tmp_framework, tmp_domain).run(
        _train_plan("dev/train_bad.py"), config={"seed": 2026}
    )
    check = [c for c in report["checks"] if c["name"] == "diagnosability"][0]
    assert check["status"] == "FAIL"
    assert "REJECT_INSTRUMENTATION" in check["detail"]
    assert report["status"] == "FAILED"
    assert report["approved_to_run"] is False


def test_diagnosability_missing_per_epoch_eval_fails(tmp_framework, tmp_domain):
    # 有 best checkpoint，但训练循环缺每 epoch 聚合打印 → FAIL
    src = NON_CONFORMANT_TRAIN.replace('torch.save(model.state_dict(), "last_model.pt")',
                                       'torch.save(model.state_dict(), "best_model.pt")')
    (tmp_domain / "dev" / "train_noeval.py").write_text(src, encoding="utf-8")
    report = preflight(tmp_framework, tmp_domain).run(
        _train_plan("dev/train_noeval.py"), config={"seed": 2026}
    )
    check = [c for c in report["checks"] if c["name"] == "diagnosability"][0]
    assert check["status"] == "FAIL"
    assert "per_epoch_eval" in check["detail"]


def test_diagnosability_missing_best_checkpoint_fails(tmp_framework, tmp_domain):
    # 有每 epoch 打印，但缺 best checkpoint 保存 → FAIL
    src = CONFORMANT_TRAIN.replace('torch.save(model.state_dict(), "best_model.pt")',
                                   'torch.save(model.state_dict(), "last_model.pt")')
    (tmp_domain / "dev" / "train_nobest.py").write_text(src, encoding="utf-8")
    report = preflight(tmp_framework, tmp_domain).run(
        _train_plan("dev/train_nobest.py"), config={"seed": 2026}
    )
    check = [c for c in report["checks"] if c["name"] == "diagnosability"][0]
    assert check["status"] == "FAIL"
    assert "best_checkpoint" in check["detail"]
    # M4（code-review）：缺 best checkpoint 不得用"可自动调整"误导 —— instrumenter 无法合成，
    # 只能是 REJECT_INSTRUMENTATION
    assert "REJECT_INSTRUMENTATION" in check["detail"]
    assert "无法由 instrumenter 合成" in check["detail"]


def test_diagnosability_skipped_when_no_train_script(tmp_framework, tmp_domain):
    # 配置级改动（不触碰训练脚本）→ 检查跳过（PASS），不误伤纯超参实验
    report = preflight(tmp_framework, tmp_domain).run(plan(), config={"seed": 2026})
    check = [c for c in report["checks"] if c["name"] == "diagnosability"][0]
    assert check["status"] == "PASS"


def test_diagnosability_skips_non_training_name_substring(tmp_framework, tmp_domain):
    """M2（code-review）：changed_files 中文件名**包含** "train" 但非训练脚本不得误判。

    契约检查只针对显式 entrypoint 或明确命名 train*.py/_train.py 的脚本；
    dev/training_utils.py 等辅助模块被改动 → 跳过检查（PASS），不阻断。
    """
    # 走 changed_files 扫描路径（不设 entrypoint）：training_utils.py 不得命中训练脚本正则
    report = preflight(tmp_framework, tmp_domain).run(
        plan(), changed_files=["dev/training_utils.py"], config={"seed": 2026}
    )
    check = [c for c in report["checks"] if c["name"] == "diagnosability"][0]
    assert check["status"] == "PASS", check
    # changed_files 中明确命名 train_custom.py 才触发契约
    (tmp_domain / "dev" / "train_custom.py").write_text(CONFORMANT_TRAIN, encoding="utf-8")
    report2 = preflight(tmp_framework, tmp_domain).run(
        plan(), changed_files=["dev/train_custom.py"], config={"seed": 2026}
    )
    check2 = [c for c in report2["checks"] if c["name"] == "diagnosability"][0]
    assert check2["status"] == "PASS"
    assert "train_custom.py" in check2["detail"]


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
