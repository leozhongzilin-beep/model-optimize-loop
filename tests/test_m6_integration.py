"""M6 集成：归因三字段 + 耗尽负面经验 + match_experience 结构化检索全链路。

复用 M5 的 fake 训练脚本（train↓ + EPE 退化 → diagnose 真实分类 OVERFITTING）与
_plan/_build_overfit_diagnosis 助手，跑通 E1→E2→E3→E4（预算耗尽舍弃）：

- E1 OVERFITTING ROLLBACK + REVISION_PACKAGE → learn 记录三字段（failure_mode/root_direction/pattern）
  + is_revision + attribution_round
- E2/E3 继续对策（ROLLBACK）→ 逐轮落库（效果 delta_rel）
- E4 预算耗尽 REJECT → learn 记录负面经验（attribution_exhausted + 对策 change + 效果 delta_rel），
  普通 REJECT 过滤豁免（O1，Q10/Q12）
- match_experience(failure_mode="OVERFITTING") 结构化检索 → 含耗尽负面经验，root_direction 过滤生效

验证 "新失败可检索过去最优对策"（M6 outcome）：耗尽方向不被过滤掉、可按根因检索到对策与效果。
"""

from orchestration.decision_engine import ATTRIBUTION_EXHAUSTED_REASON
from orchestration.learn import load_experiences, match_experience
from tests.loop_harness import RoundDriver, make_goal, write_fake_train
from tests.test_m5_integration import (
    FAKE_OVERFIT_SCRIPT,
    M5_BASELINE,
    _build_overfit_diagnosis,
    _git,
    _plan,
)


def _run_exhaust_loop(tmp_framework, tmp_domain) -> RoundDriver:
    """E1(OVERFITTING,5.9) → E2(6.0) → E3(6.1) → E4(6.2,预算耗尽 REJECT)。"""
    write_fake_train(tmp_domain, FAKE_OVERFIT_SCRIPT)
    _git(tmp_domain, "init", "-q")
    _git(tmp_domain, "config", "user.email", "t@t")
    _git(tmp_domain, "config", "user.name", "t")
    _git(tmp_domain, "add", ".")
    _git(tmp_domain, "commit", "-q", "-m", "baseline")

    # 归因闭环需连续 4 轮不触发 no-improvement 终止（预算耗尽前不算无进展）
    driver = RoundDriver(tmp_framework, tmp_domain, goal=make_goal(no_improvement_rounds=10))
    rounds = [(5.9, None), (6.0, None), (6.1, None), (6.2, "EXP-E3")]
    for i, (epe, parent) in enumerate(rounds, 1):
        diag = _build_overfit_diagnosis(tmp_framework, tmp_domain, epe=epe)
        assert diag.failure_mode == "OVERFITTING", diag.failure_mode
        state = driver.sm.load_state()
        out = driver.run_one_round(
            plan=_plan(f"EXP-E{i}", parent, {"lr": 0.001 / i}),
            scripted_metrics={"EPE": epe, "L2": 42364.0, "PVB": 44715.0},
            baseline=M5_BASELINE, best=None, diagnosis=diag,
            attribution_rounds=state.attribution_rounds,
            is_revision=True, root_direction="overfitting_revision",
        )
        if i < 4:
            assert out.decision.decision == "ROLLBACK"
        else:
            assert out.decision.decision == "REJECT"
            # 精确钉住 reason 契约（与 decision_engine.ATTRIBUTION_EXHAUSTED_REASON 单源一致）
            assert out.decision.reason == ATTRIBUTION_EXHAUSTED_REASON
    return driver


class TestM6KnowledgeAccumulation:
    def test_full_loop_records_three_fields_and_exhaustion(self, tmp_framework, tmp_domain):
        driver = _run_exhaust_loop(tmp_framework, tmp_domain)
        records = load_experiences(driver.exp_file)
        # E1: ROLLBACK + REVISION_PACKAGE → 三字段 + is_revision 落库
        e1 = [r for r in records if r["experiment_id"] == "EXP-E1"][0]
        assert e1["failure_mode"] == "OVERFITTING"
        assert e1["root_direction"] == "overfitting_revision"
        assert e1["pattern"] is not None  # 诊断派生（diagnosis.summary）
        assert e1["is_revision"] is True
        assert e1["attribution_round"] == 1
        assert e1["outcome"] == "negative"
        assert e1["rolled_back"] is True

        # E4: 预算耗尽 REJECT → 负面经验（对策 change + 效果 delta_rel + 耗尽标记）
        e4 = [r for r in records if r["experiment_id"] == "EXP-E4"][0]
        assert e4["decision"] == "REJECT"
        assert e4["attribution_exhausted"] is True
        assert e4["failure_mode"] == "OVERFITTING"
        assert e4["root_direction"] == "overfitting_revision"
        assert e4["attribution_rounds"] == 3
        assert e4["delta_rel"] < 0  # 对策效果：主指标仍退化
        assert "lr" in e4["change"]  # 对策落库（该方向最后尝试的改动）

    def test_match_experience_retrieves_exhausted_countermeasure(self, tmp_framework, tmp_domain):
        driver = _run_exhaust_loop(tmp_framework, tmp_domain)
        hits = match_experience(
            failure_mode="OVERFITTING", root_direction="overfitting_revision",
            experience_file=driver.exp_file, top_k=10,
        )
        # 结构化检索：failure_mode 主键 → 4 条全命中（含耗尽负面经验，不被过滤）
        assert len(hits) == 4
        assert all(h["failure_mode"] == "OVERFITTING" for h in hits)
        assert all(h["root_direction"] == "overfitting_revision" for h in hits)
        ids = {h["experiment_id"] for h in hits}
        assert {"EXP-E1", "EXP-E2", "EXP-E3", "EXP-E4"} == ids
        # 耗尽负面经验带对策（change）与效果（delta_rel），供后续归因"别重试/最优对策"参考
        ex = [h for h in hits if h["experiment_id"] == "EXP-E4"][0]
        assert ex["attribution_exhausted"] is True
        assert ex["change"] and ex["delta_rel"] is not None

    def test_diagnosis_required_for_failure_mode_retrieval(self, tmp_framework, tmp_domain):
        """无 diagnosis 的旧路径（纯超参实验）记录 failure_mode=None → 结构化检索不误命中。

        用 FAKE_OVERFIT_SCRIPT 满足 M4 diagnosability 契约（preflight 阻断检查会读文件内容）；
        runtime 阶段 runner 会覆盖为默认脚本打印脚本化指标，与 M5 集成一致。
        """
        driver = RoundDriver(tmp_framework, tmp_domain)
        write_fake_train(tmp_domain, FAKE_OVERFIT_SCRIPT)
        out = driver.run_one_round(
            plan=_plan("EXP-OLD", None, {"lr": 0.001}),
            scripted_metrics={"EPE": 5.2, "L2": 42364.0, "PVB": 44715.0},
            baseline={"EPE": 5.6, "L2": 42364.0, "PVB": 44715.0},
            best=None, diagnosis=None,  # 无归因
        )
        assert out.decision.decision == "KEEP_AS_BEST"
        records = load_experiences(driver.exp_file)
        assert len(records) == 1
        assert records[0]["failure_mode"] is None
        # failure_mode 主键检索不返回无 diagnosis 的经验（根因未分类，不当作 OVERFITTING 对策）
        hits = match_experience(failure_mode="OVERFITTING", experience_file=driver.exp_file)
        assert hits == []
