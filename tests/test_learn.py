"""learn 经验记录与检索测试 (grill-me Feature 2)。"""

import json

from orchestration.learn import learn, load_experiences, main, match_experience
from orchestration.registry import Registry
from orchestration.schema import Candidate, Decision, ExperimentRecord, ResearchGoal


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

    def test_reject_not_recorded(self, tmp_path):
        f = tmp_path / "exp.jsonl"
        d = learn(
            candidate=cand(), result={"EPE": 5.6}, baseline={"EPE": 5.6},
            decision=decision("REJECT"), goal=goal(),
            registry=Registry(tmp_path / "reg"), experience_file=f,
        )
        assert d is None
        assert load_experiences(f) == []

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
