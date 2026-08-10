"""learn 经验记录与检索测试 (grill-me Feature 2 + M6 归因三字段)。"""

import json

from orchestration.learn import learn, load_experiences, main, match_experience
from orchestration.registry import Registry
from orchestration.schema import (
    Candidate,
    Decision,
    Diagnosis,
    ExperimentRecord,
    Finding,
    ResearchGoal,
)


def goal() -> ResearchGoal:
    return ResearchGoal(
        goal_id="GOAL-ILT-001", title="t", domain="ai_ilt",
        primary_metric={"name": "EPE", "direction": "minimize", "target": 5.0},
    )


def cand(**overrides) -> Candidate:
    base = {
        "experiment_id": "EXP-0042",
        "parent_run_id": "EXP-0038",
        "type": "LOSS_CHANGE",
        "risk_level": "L2",
        "hypothesis_block": {
            "observation": "corner EPE 高",
            "diagnosis": "corner EPE 高，损失对边界惩罚不足",
            "hypothesis": "corner loss 降低 corner EPE",
            "change": "corner_loss.py + weight 0.1",
            "falsification_condition": "EPE 改善<0.1",
        },
        "changes": {"loss.weight": 0.1},
        "description": "corner-aware loss",
    }
    base.update(overrides)
    return Candidate.model_validate(base)


def decision(d: str) -> Decision:
    return Decision(experiment_id="EXP-0042", decision=d, reason="r")


def seed_registry(tmp_path, cur_seed, parent_seed):
    reg = Registry(tmp_path / "reg")
    reg.insert_experiment(ExperimentRecord(
        experiment_id="EXP-0038", goal_id="G", type="BASELINE_REPRODUCTION",
        status="COMPLETED", seed=parent_seed,
    ))
    reg.insert_experiment(ExperimentRecord(
        experiment_id="EXP-0042", goal_id="G", type="LOSS_CHANGE",
        status="COMPLETED", seed=cur_seed, parent_id="EXP-0038",
    ))
    return reg


class TestRecordTriggers:
    def test_keep_as_best_records_confirmed(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
        )
        assert d is not None
        assert d["confirmed"] is True
        assert d["outcome"] == "positive"
        assert d["change_type"] == "LOSS_CHANGE"
        assert d["diagnosis"] == "corner EPE 高，损失对边界惩罚不足"

    def test_reject_now_recorded_as_negative(self, tmp_path):
        """M4: REJECT with valid metrics is now recorded as negative evidence."""
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.6}, baseline={"EPE": 5.6},
            decision=decision("REJECT"), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
        )
        assert d is not None
        assert d["outcome"] == "negative"

    def test_human_review_not_recorded(self, tmp_path):
        # 待人工审查的未验证结果不记录（L3/L4 晋级待审 / 指标改善但假设证伪）——
        # 评审通过前不当作确认知识，避免污染 match_experience 检索
        f = tmp_path / "exp.jsonl"
        for reason in ("promotion_requires_independent_review",
                       "metrics_improved_but_hypothesis_falsified"):
            d = learn(
                candidate=cand(), result={"EPE": 5.2}, baseline={"EPE": 5.6},
                decision=Decision(experiment_id="EXP-0042", decision="REQUEST_HUMAN_REVIEW",
                                  reason=reason),
                goal=goal(), registry=Registry(tmp_path / "reg"), experience_file=f,
            )
            assert d is None, reason
        assert load_experiences(f) == []

    def test_rollback_with_regression_recorded(self, tmp_path):
        # M4: 主指标明显恶化 → ROLLBACK 记录负面知识（负面方向被回滚，供 match_experience 检索）
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 6.0}, baseline={"EPE": 5.6},
            decision=decision("ROLLBACK"), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
        )
        assert d is not None
        assert d["outcome"] == "negative"
        assert d["rolled_back"] is True
        assert d["decision"] == "ROLLBACK"
        assert d["reason"] == "r"
        assert d["delta_rel"] < 0

    def test_rollback_run_failure_recorded_no_metrics(self, tmp_path):
        # run 失败 ROLLBACK 无主指标 → 仍记录（delta_rel=None），负面方向可检索
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={}, baseline={},
            decision=Decision(experiment_id="EXP-0042", decision="ROLLBACK",
                              reason="run_failed_auto_rollback"),
            goal=goal(), registry=Registry(tmp_path / "reg"), experience_file=f,
        )
        assert d is not None
        assert d["rolled_back"] is True
        assert d["delta_rel"] is None
        assert d["reason"] == "run_failed_auto_rollback"

    def test_keep_as_candidate_primary_regressed(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.63}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_CANDIDATE"), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
        )
        assert d is not None
        assert d["primary_regressed"] is True


class TestSeedControlled:
    def test_same_seed_records(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("RUN_CONFIRMATION"), goal=goal(),
            registry=seed_registry(tmp_path, cur_seed=2026, parent_seed=2026), experience_file=f,
        )
        assert d is not None
        assert d["seed_controlled"] is True
        assert d["outcome"] == "positive"

    def test_same_seed_negative_outcome_records(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 6.0}, baseline={"EPE": 5.6},
            decision=decision("RUN_CONFIRMATION"), goal=goal(),
            registry=seed_registry(tmp_path, cur_seed=2026, parent_seed=2026), experience_file=f,
        )
        assert d is not None
        assert d["seed_controlled"] is True
        assert d["outcome"] == "negative"

    def test_different_seed_not_recorded(self, tmp_path):
        # 单 seed 但 seed 与父不同（非受控）→ 不记录
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("RUN_CONFIRMATION"), goal=goal(),
            registry=seed_registry(tmp_path, cur_seed=2027, parent_seed=2026), experience_file=f,
        )
        assert d is None

    def test_confirmation_appends_superseding_record(self, tmp_path):
        # 同一实验先 seed_controlled 记录，后 confirmed 追加 → 两条都在，match 时确认优先
        f = tmp_path / "exp.jsonl"
        reg = seed_registry(tmp_path, cur_seed=2026, parent_seed=2026)
        learn(
            candidate=cand(), result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("RUN_CONFIRMATION"), goal=goal(), registry=reg, experience_file=f,
        )
        learn(
            candidate=cand(), result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(), registry=reg, experience_file=f,
        )
        recs = load_experiences(f)
        assert len(recs) == 2
        assert recs[0]["seed_controlled"] is True
        assert recs[1]["confirmed"] is True
        assert recs[0]["experience_id"].endswith("#1")
        assert recs[1]["experience_id"].endswith("#2")


class TestMatchExperience:
    def _seed_two(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        learn(
            candidate=cand(experiment_id="EXP-0001", parent_run_id=None),
            result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "reg1"), experience_file=f,
        )
        learn(
            candidate=cand(experiment_id="EXP-0002", parent_run_id=None, type="HYPERPARAMETER_SEARCH",
                           hypothesis_block=None),
            result={"EPE": 5.1}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "reg2"), experience_file=f,
        )
        return f

    def test_filters_by_metric_and_change_type(self, tmp_path):
        f = self._seed_two(tmp_path)
        hits = match_experience(metric="EPE", change_type="LOSS_CHANGE", experience_file=f)
        assert len(hits) == 1
        assert hits[0]["change_type"] == "LOSS_CHANGE"
        assert "match_score" in hits[0]

    def test_ranks_by_diagnosis_overlap(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        learn(
            candidate=cand(experiment_id="EXP-0001", parent_run_id=None),
            result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "reg1"), experience_file=f,
        )
        learn(
            candidate=cand(experiment_id="EXP-0002", parent_run_id=None,
                           hypothesis_block={
                               "observation": "收敛震荡",
                               "diagnosis": "训练震荡 优化器不稳",
                               "hypothesis": "换优化器",
                               "change": "adamw",
                               "falsification_condition": "x",
                           }),
            result={"EPE": 5.0}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "reg2"), experience_file=f,
        )
        hits = match_experience(
            metric="EPE", change_type="LOSS_CHANGE",
            diagnosis_text="corner EPE 高 边界惩罚不足", experience_file=f,
        )
        # 与 "corner EPE 高" 重叠更多的 EXP-0001 排第一
        assert hits[0]["experiment_id"] == "EXP-0001"
        assert hits[0]["match_score"] >= hits[1]["match_score"]

    def test_rolled_back_record_retrievable_by_match(self, tmp_path):
        # M4: 回滚负面知识可经 match_experience 检索（diagnosis 词重叠 + rolled_back 标记）
        f = tmp_path / "exp.jsonl"
        learn(
            candidate=cand(
                experiment_id="EXP-0099", parent_run_id=None,
                hypothesis_block={
                    "observation": "corner EPE 高",
                    "diagnosis": "corner EPE 高，损失对边界惩罚不足",
                    "hypothesis": "corner loss 降低 corner EPE",
                    "change": "corner_loss.py + weight 0.5",
                    "falsification_condition": "EPE 改善<0.1",
                },
            ),
            result={"EPE": 6.1}, baseline={"EPE": 5.6},
            decision=Decision(experiment_id="EXP-0099", decision="ROLLBACK",
                              reason="primary_regressed_rollback"),
            goal=goal(), registry=Registry(tmp_path / "reg"), experience_file=f,
        )
        hits = match_experience(
            metric="EPE", change_type="LOSS_CHANGE",
            diagnosis_text="corner EPE 高 边界惩罚不足", experience_file=f,
        )
        assert len(hits) == 1
        assert hits[0]["rolled_back"] is True
        assert hits[0]["outcome"] == "negative"


class TestCli:
    """Round 0 CLI（python -m orchestration.learn --diagnose ...）——确定性经验检索入口。"""

    def _seed(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        learn(
            candidate=cand(), result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
        )
        return f

    def test_cli_json_returns_matches_by_diagnosis(self, tmp_path, capsys, monkeypatch):
        f = self._seed(tmp_path)
        monkeypatch.setattr("orchestration.learn.default_experience_file",
                            lambda root=None: f)
        rc = main(["--diagnose", "corner EPE 高 边界惩罚不足", "--json"])
        out = capsys.readouterr().out
        assert rc == 0
        hits = json.loads(out)
        assert len(hits) == 1
        assert hits[0]["change_type"] == "LOSS_CHANGE"
        assert "corner EPE 高" in hits[0]["diagnosis"]
        assert "match_score" in hits[0]

    def test_cli_no_match_prints_none(self, tmp_path, capsys, monkeypatch):
        # metric 过滤后为空才触发 "No matched"（score=0 的记录仍会按 recency 返回）
        empty = tmp_path / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        monkeypatch.setattr("orchestration.learn.default_experience_file",
                            lambda root=None: empty)
        rc = main(["--diagnose", "zzz", "--top-k", "1"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "No matched experiences." in out


# ============================================================================ #
# M6 知识沉淀：failure_mode/root_direction/pattern 三字段 + 负面经验带对策 +
# match_experience 按 failure_mode 主键结构化检索（PRD Q12 / M6 单测）
# ============================================================================ #


def _diag(fm="OVERFITTING", summary="过拟合：best 后 eval 回升，train 仍在降") -> Diagnosis:
    return Diagnosis(
        experiment_id="EXP-0042", summary=summary, failure_mode=fm,
        findings=[Finding(type="NEGATIVE", claim=summary, evidence=[], confidence=0.9)],
    )


def _revision_decision(fm="OVERFITTING", round_=1) -> Decision:
    """REVISION_PACKAGE 方向级对策包（E1 ROLLBACK 决策携带，Q8 R-B）。"""
    return Decision(
        experiment_id="EXP-0042", decision="ROLLBACK", reason="primary_regressed_rollback",
        next_experiment={
            "type": "REVISION_PACKAGE", "is_revision": True, "exploratory": True,
            "root_direction": f"{fm.lower()}_revision", "failure_mode": fm,
            "attribution_round": round_, "max_attribution_rounds": 3,
            "focus": "single_primary_hypothesis",
        },
    )


def _exhausted_decision(fm="OVERFITTING") -> Decision:
    """归因预算耗尽 → 方向舍弃（O1），REJECT 不带 next_experiment。"""
    return Decision(
        experiment_id="EXP-0042", decision="REJECT",
        reason="attribution_budget_exhausted_discard",
        evidence=[f"failure_mode={fm}", "attribution_rounds=3 >= max=3"],
    )


class TestLearnAttributionFields:
    """M6: 三字段（failure_mode/root_direction/pattern）落库 + 负面经验带对策。"""

    def test_rollback_revision_writes_three_fields(self, tmp_path):
        """E1 ROLLBACK + REVISION_PACKAGE：failure_mode/root_direction/pattern + is_revision 落库。"""
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.9}, baseline={"EPE": 5.6},
            decision=_revision_decision(), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
            diagnosis=_diag(), attribution_rounds=0,
        )
        assert d is not None
        assert d["failure_mode"] == "OVERFITTING"
        assert d["root_direction"] == "overfitting_revision"
        assert d["pattern"] == "过拟合：best 后 eval 回升，train 仍在降"
        assert d["is_revision"] is True
        assert d["attribution_round"] == 1
        assert d["outcome"] == "negative"
        assert d["rolled_back"] is True

    def test_keep_as_best_with_diagnosis_writes_failure_mode(self, tmp_path):
        """KEEP_AS_BEST 带 diagnosis → failure_mode + pattern 落库（根因可检索正面对策）。"""
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
            diagnosis=_diag("SEED_NOISE", "退化在噪声带内"),
        )
        assert d is not None
        assert d["failure_mode"] == "SEED_NOISE"
        assert d["pattern"] == "退化在噪声带内"
        assert d["confirmed"] is True
        assert d["root_direction"] is None

    def test_exhaustion_reject_records_negative_experience_with_effect(self, tmp_path):
        """M6 核心：归因预算耗尽 REJECT → 负面经验（附对策+效果），不再被过滤。"""
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 6.2}, baseline={"EPE": 5.6},
            decision=_exhausted_decision(), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
            diagnosis=_diag(), root_direction="overfitting_revision", attribution_rounds=3,
        )
        assert d is not None
        assert d["decision"] == "REJECT"
        assert d["reason"] == "attribution_budget_exhausted_discard"
        assert d["attribution_exhausted"] is True
        assert d["outcome"] == "negative"
        assert d["failure_mode"] == "OVERFITTING"
        assert d["root_direction"] == "overfitting_revision"
        assert d["attribution_rounds"] == 3
        assert d["delta_rel"] < 0  # 对策效果：主指标仍退化
        # 对策（该方向最后尝试的改动）落库，供 match_experience 检索"别重试/最优对策"
        assert d["change"] == "corner_loss.py + weight 0.1"

    def test_plain_reject_now_recorded(self, tmp_path):
        """M4: all REJECT with valid metrics are recorded as negative evidence."""
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.6}, baseline={"EPE": 5.6},
            decision=Decision(experiment_id="EXP-0042", decision="REJECT", reason="no_improvement"),
            goal=goal(), registry=Registry(tmp_path / "reg"), experience_file=f,
            diagnosis=_diag(),
        )
        assert d is not None
        assert d["outcome"] == "negative"

    def test_exhaustion_reject_without_diagnosis_still_records(self, tmp_path):
        """耗尽舍弃即使缺 diagnosis 也记录（方向丢弃事实仍沉淀；failure_mode 留 None）。"""
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 6.2}, baseline={"EPE": 5.6},
            decision=_exhausted_decision(), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
            root_direction="overfitting_revision", attribution_rounds=3,
        )
        assert d is not None
        assert d["attribution_exhausted"] is True
        assert d["failure_mode"] is None
        assert d["root_direction"] == "overfitting_revision"

    def test_exhaustion_reject_missing_primary_records(self, tmp_path):
        """耗尽舍弃无主指标（run 失败路径）→ delta_rel=None 仍记录（负面方向可检索）。"""
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={}, baseline={},
            decision=_exhausted_decision(), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
            root_direction="overfitting_revision", attribution_rounds=3,
        )
        assert d is not None
        assert d["attribution_exhausted"] is True
        assert d["delta_rel"] is None
        assert d["outcome"] == "negative"

    def test_exhaustion_decision_carried_failure_mode_recovered(self, tmp_path):
        """MEDIUM-1（code-review）：调用方只透传 REVISION_PACKAGE 决策而未传 Diagnosis 时，
        failure_mode/root_direction 从 next_experiment 恢复，结构化检索主键不丢。"""
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 6.0}, baseline={"EPE": 5.6},
            decision=_revision_decision(), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
            diagnosis=None,  # 决策携带，无 Diagnosis 对象
        )
        assert d is not None
        assert d["failure_mode"] == "OVERFITTING"
        assert d["root_direction"] == "overfitting_revision"
        assert d["is_revision"] is True


class TestMatchExperienceStructured:
    """M6: match_experience 按 failure_mode 主键结构化检索 → 最优对策排第一。"""

    def _seed_overfit_pair(self, tmp_path):
        """同一 failure_mode 两条经验：一条正面对策（改善）、一条负面（退化）。"""
        f = tmp_path / "exp.jsonl"
        # 正面：KEEP_AS_BEST，EPE 5.2 vs 5.6 → delta>0（最优对策）
        learn(
            candidate=cand(experiment_id="EXP-P", parent_run_id=None,
                           hypothesis_block={
                               "observation": "过拟合",
                               "diagnosis": "过拟合：加正则",
                               "hypothesis": "dropout 0.2 缓解过拟合",
                               "change": "dropout 0.2",
                               "falsification_condition": "EPE 改善<0.1",
                           }),
            result={"EPE": 5.2}, baseline={"EPE": 5.6},
            decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "regP"), experience_file=f,
            diagnosis=_diag(),
        )
        # 负面：ROLLBACK，EPE 6.0 vs 5.6 → delta<0（失败对策）
        learn(
            candidate=cand(experiment_id="EXP-N", parent_run_id=None,
                           hypothesis_block={
                               "observation": "过拟合",
                               "diagnosis": "过拟合：加正则",
                               "hypothesis": "weight decay 增大",
                               "change": "wd 0.1",
                               "falsification_condition": "EPE 改善<0.1",
                           }),
            result={"EPE": 6.0}, baseline={"EPE": 5.6},
            decision=_revision_decision(), goal=goal(),
            registry=Registry(tmp_path / "regN"), experience_file=f,
            diagnosis=_diag(),
        )
        return f

    def test_failure_mode_primary_key_filters(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        # 同 metric 下两条经验：OVERFITTING（EXP-P）+ SEED_NOISE（EXP-S）
        learn(
            candidate=cand(experiment_id="EXP-P", parent_run_id=None), result={"EPE": 5.2},
            baseline={"EPE": 5.6}, decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "regP"), experience_file=f, diagnosis=_diag(),
        )
        learn(
            candidate=cand(experiment_id="EXP-S", parent_run_id=None), result={"EPE": 5.5},
            baseline={"EPE": 5.6}, decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "regS"), experience_file=f,
            diagnosis=_diag("SEED_NOISE", "退化在噪声带内"),
        )
        hits = match_experience(failure_mode="OVERFITTING", experience_file=f)
        assert [h["experiment_id"] for h in hits] == ["EXP-P"]

    def test_failure_mode_ranks_best_countermeasure_first(self, tmp_path):
        f = self._seed_overfit_pair(tmp_path)
        hits = match_experience(failure_mode="OVERFITTING", experience_file=f)
        assert len(hits) == 2
        # 最优对策（改善的正面对策）排第一；负面失败对策靠后
        assert hits[0]["experiment_id"] == "EXP-P"
        assert hits[0]["delta_rel"] > 0
        assert hits[1]["experiment_id"] == "EXP-N"
        assert hits[1]["delta_rel"] < 0

    def test_failure_mode_negative_least_bad_first(self, tmp_path):
        """全负面时按效果降序：最不差的（delta 最接近 0）在前，供"最优对策"参考。"""
        f = tmp_path / "exp.jsonl"
        learn(
            candidate=cand(experiment_id="EXP-A", parent_run_id=None), result={"EPE": 5.77},
            baseline={"EPE": 5.6}, decision=_revision_decision(), goal=goal(),
            registry=Registry(tmp_path / "regA"), experience_file=f, diagnosis=_diag(),
        )
        learn(
            candidate=cand(experiment_id="EXP-B", parent_run_id=None), result={"EPE": 6.0},
            baseline={"EPE": 5.6}, decision=_revision_decision(), goal=goal(),
            registry=Registry(tmp_path / "regB"), experience_file=f, diagnosis=_diag(),
        )
        hits = match_experience(failure_mode="OVERFITTING", experience_file=f)
        assert len(hits) == 2
        assert hits[0]["experiment_id"] == "EXP-A"  # delta=-0.03 > -0.07 → 排前
        assert hits[1]["experiment_id"] == "EXP-B"

    def test_failure_mode_without_metric_still_filters(self, tmp_path):
        """failure_mode 主键检索不要求 metric（根因跨指标语义一致）。"""
        f = self._seed_overfit_pair(tmp_path)
        hits = match_experience(failure_mode="OVERFITTING", experience_file=f, metric=None)
        assert len(hits) == 2
        assert all(h["failure_mode"] == "OVERFITTING" for h in hits)

    def test_without_failure_mode_preserves_old_ranking(self, tmp_path):
        """M6 向后兼容：不传 failure_mode → 旧行为（metric 过滤 + 诊断词重叠排序）。"""
        f = self._seed_overfit_pair(tmp_path)
        hits = match_experience(metric="EPE", change_type="LOSS_CHANGE",
                                diagnosis_text="过拟合 加正则", experience_file=f)
        assert len(hits) == 2
        assert "match_score" in hits[0]  # 旧契约保留 match_score


class TestCliFailureMode:
    """Round 0 CLI 结构化检索（--failure-mode）。"""

    def test_cli_failure_mode_json(self, tmp_path, capsys, monkeypatch):
        f = tmp_path / "exp.jsonl"
        learn(
            candidate=cand(experiment_id="EXP-P", parent_run_id=None), result={"EPE": 5.2},
            baseline={"EPE": 5.6}, decision=decision("KEEP_AS_BEST"), goal=goal(),
            registry=Registry(tmp_path / "regP"), experience_file=f, diagnosis=_diag(),
        )
        monkeypatch.setattr("orchestration.learn.default_experience_file",
                            lambda root=None: f)
        rc = main(["--failure-mode", "OVERFITTING", "--json"])
        out = capsys.readouterr().out
        assert rc == 0
        hits = json.loads(out)
        assert len(hits) == 1
        assert hits[0]["failure_mode"] == "OVERFITTING"
        assert "match_score" in hits[0]
