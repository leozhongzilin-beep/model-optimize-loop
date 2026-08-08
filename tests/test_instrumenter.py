"""M4 instrumenter 测试 (PRD §6 AST 静态注入 + 测试决策表)。

契约：
- 规范脚本（循环内已有 `[Epoch N]: L2 ...; PVBand ...; EPE ...` 打印 + best checkpoint 保存）
  → instrument 返回 PASS，源码零改动。
- 非规范脚本（有训练循环 + 可定位的指标 dict，但缺每 epoch 打印）→ INSTRUMENTED，
  循环末尾注入评估打印，改写副本；loss/optimizer/scheduler 逐字节不变（语义等价）。
- 无法调整（无训练循环 / 循环内无可定位指标源）→ REJECT_INSTRUMENTATION。
- best checkpoint 缺失 → check_diagnosability 报告 best_checkpoint=False。
"""

from orchestration.instrumenter import check_diagnosability, instrument

CANONICAL = '''\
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

NON_CANONICAL = '''\
import torch


def train(model, loader, epochs=10):
    optimizer = torch.optim.Adam(model.parameters())
    for epoch in range(epochs):
        model.train()
        loss = model(loader)
        metrics = {"L2": loss.item(), "PVB": 20.0, "EPE": 5.0}
        optimizer.step()
    torch.save(model.state_dict(), "best_model.pt")
'''

NO_LOOP = '''\
import torch


def train(model, loader):
    model.train()
    torch.save(model.state_dict(), "best_model.pt")
'''

NO_METRIC = '''\
import torch


def train(model, loader, epochs=10):
    optimizer = torch.optim.Adam(model.parameters())
    for epoch in range(epochs):
        model.train()
        loss = model(loader)
        optimizer.step()
    torch.save(model.state_dict(), "best_model.pt")
'''

NO_BEST_CHECKPOINT = '''\
import torch


def train(model, loader, epochs=10):
    optimizer = torch.optim.Adam(model.parameters())
    for epoch in range(epochs):
        model.train()
        loss = model(loader)
        metrics = {"L2": loss.item(), "PVB": 20.0, "EPE": 5.0}
        print(f"[Epoch {epoch}]: L2 {metrics['L2']:.0f}; PVBand {metrics['PVB']:.0f}; EPE {metrics['EPE']:.1f}")
        optimizer.step()
    torch.save(model.state_dict(), "last_model.pt")
'''


class TestInstrumentCanonical:
    def test_canonical_script_passes_unchanged(self):
        res = instrument(CANONICAL)
        assert res.status == "PASS"
        assert res.reason.startswith("already_conformant")
        assert res.source == CANONICAL  # 零改动，不污染原文件


class TestInstrumentNonCanonical:
    def test_injects_epoch_eval_at_loop_end(self):
        res = instrument(NON_CANONICAL)
        assert res.status == "INSTRUMENTED"
        # 注入的打印语句符合 metric_parser 每 epoch 聚合行格式
        assert "[Epoch" in res.source
        assert "PVBand" in res.source
        # 注入点位于循环内（缩进 8 空格）
        assert "\n        print(f\"[Epoch {epoch}]: L2 {metrics['L2']:.0f}" in res.source
        assert res.injected  # 注入点有描述

    def test_semantic_equivalence_loss_optimizer_unchanged(self):
        res = instrument(NON_CANONICAL)
        # loss/optimizer/scheduler 语句逐字节保留（仅新增评估打印，不改训练机制）
        assert "loss = model(loader)" in res.source
        assert "optimizer.step()" in res.source
        assert "torch.optim.Adam(model.parameters())" in res.source
        assert "torch.save(model.state_dict(), \"best_model.pt\")" in res.source
        # 原文件不污染：改写仅发生在副本字符串上
        assert "for epoch in range(epochs):" in res.source


class TestInstrumentReject:
    def test_no_training_loop_rejected(self):
        res = instrument(NO_LOOP)
        assert res.status == "REJECT_INSTRUMENTATION"
        assert "no_training_loop" in res.reason
        assert res.source == NO_LOOP

    def test_no_metric_source_rejected(self):
        res = instrument(NO_METRIC)
        assert res.status == "REJECT_INSTRUMENTATION"
        assert "metric_source" in res.reason
        assert res.source == NO_METRIC


class TestTrainingLoopSelection:
    def test_prepare_helper_loop_not_selected(self):
        """H1（code-review）：BFS 顺序 ≠ 源码顺序 —— 辅助函数先定义时不得把评估打印注入它的循环。

        仅带训练信号（loss.backward / optimizer.step）的循环才是训练循环。
        """
        src = '''\
import torch


def prepare(data):
    for i in range(5):
        m = {"L2": 1.0, "PVB": 2.0, "EPE": 3.0}
        print("prep", i)


def train(model, loader, epochs=3):
    optimizer = torch.optim.Adam(model.parameters())
    for epoch in range(epochs):
        loss = model(loader)
        metrics = {"L2": loss.item(), "PVB": 20.0, "EPE": 5.0}
        loss.backward()
        optimizer.step()
    torch.save(model.state_dict(), "best_model.pt")
'''
        res = instrument(src)
        assert res.status == "INSTRUMENTED", res.reason
        # 注入点引用训练循环的 metrics（而非 prepare 的 m），且位于 train 循环内
        assert "{metrics['L2']:.0f}" in res.source
        assert "{m['L2']:.0f}" not in res.source
        # prepare 的循环零改动（不注入）
        assert 'print("prep", i)' in res.source
        # 注入发生在 loss.backward()/optimizer.step() 之后
        assert res.source.index("optimizer.step()") < res.source.index('print(f"[Epoch')


class TestInstrumentRejectEdge:
    def test_tuple_loop_target_rejected(self):
        """H2（code-review）：`for epoch, batch in enumerate(...)` 目标非单 Name，
        注入会引用不存在的 epoch 变量 → 拒绝而非产出崩溃脚本（语义等价承诺）。
        """
        src = '''\
import torch


def train(model, loader, epochs=3):
    optimizer = torch.optim.Adam(model.parameters())
    for epoch, batch in enumerate(loader):
        loss = model(batch)
        metrics = {"L2": loss.item(), "PVB": 20.0, "EPE": 5.0}
        optimizer.step()
    torch.save(model.state_dict(), "best_model.pt")
'''
        res = instrument(src)
        assert res.status == "REJECT_INSTRUMENTATION", res.status
        assert "epoch_var" in res.reason

    def test_conditional_metric_assignment_rejected(self):
        """H2（code-review）：指标 dict 仅在条件分支内赋值 → 循环末尾注入可能引用未绑定
        变量 → 拒绝而非产出 NameError 脚本。
        """
        src = '''\
import torch


def train(model, loader, epochs=3):
    optimizer = torch.optim.Adam(model.parameters())
    for epoch in range(epochs):
        loss = model(loader)
        if epoch % 2 == 0:
            metrics = {"L2": loss.item(), "PVB": 20.0, "EPE": 5.0}
        optimizer.step()
    torch.save(model.state_dict(), "best_model.pt")
'''
        res = instrument(src)
        assert res.status == "REJECT_INSTRUMENTATION", res.status
        assert "metric_source" in res.reason


class TestCheckDiagnosability:
    def test_conformant_reports_both(self):
        facts = check_diagnosability(CANONICAL)
        assert facts["per_epoch_eval"] is True
        assert facts["best_checkpoint"] is True
        assert facts["adjustable"] is True

    def test_missing_best_checkpoint_detected(self):
        facts = check_diagnosability(NO_BEST_CHECKPOINT)
        assert facts["per_epoch_eval"] is True
        assert facts["best_checkpoint"] is False
        assert facts["adjustable"] is True  # 打印可注入，但契约缺 best checkpoint

    def test_missing_per_epoch_eval_detected(self):
        facts = check_diagnosability(NON_CANONICAL)
        assert facts["per_epoch_eval"] is False
        assert facts["best_checkpoint"] is True
        assert facts["adjustable"] is True

    def test_no_loop_not_adjustable(self):
        facts = check_diagnosability(NO_LOOP)
        assert facts["adjustable"] is False


class TestInstrumentEndToEnd:
    def test_preflight_fail_to_instrumented_pass(self, tmp_framework, tmp_domain):
        """L3（code-review）：preflight-FAIL（缺 per_epoch_eval）→ instrument 注入 →
        改写副本重新 preflight 通过。验证"可经 instrumenter 注入"不是空头承诺。"""
        from orchestration.preflight import Preflight
        from orchestration.schema import ExperimentPlan

        # 非规范脚本：有训练循环 + best checkpoint，但缺每 epoch 打印
        non_conformant = NON_CANONICAL
        (tmp_domain / "dev" / "train_auto.py").write_text(non_conformant, encoding="utf-8")
        plan = ExperimentPlan.model_validate({
            "experiment_id": "EXP-AUTO", "goal_id": "GOAL-ILT-001",
            "type": "TRAINING_STRATEGY_CHANGE", "risk_level": "L2",
            "changes": {"entrypoint": "dev/train_auto.py"},
            "changed_files": ["dev/train_auto.py"], "hypothesis": "自动注入",
        })
        pf = Preflight(tmp_framework, domain_repo_root=tmp_domain)
        r1 = pf.run(plan, changed_files=["dev/train_auto.py"], config={"seed": 2026})
        check1 = [c for c in r1["checks"] if c["name"] == "diagnosability"][0]
        assert check1["status"] == "FAIL"  # 缺 per_epoch_eval → 阻断确认
        assert "instrumenter 注入" in check1["detail"]

        # instrument 生成改写副本 → 重新 preflight 通过（契约满足）
        src = non_conformant
        res = instrument(src)
        assert res.status == "INSTRUMENTED"
        (tmp_domain / "dev" / "train_auto.py").write_text(res.source, encoding="utf-8")
        r2 = pf.run(plan, changed_files=["dev/train_auto.py"], config={"seed": 2026})
        check2 = [c for c in r2["checks"] if c["name"] == "diagnosability"][0]
        assert check2["status"] == "PASS"
        assert r2["approved_to_run"] is True
