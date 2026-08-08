"""M2 归因引擎测试 (PRD §2 + Q18 判定表)：四类失败模式确定性分类。

只测外部行为（给定信封 → 期望 failure_mode），不测实现细节。纯函数黑盒 TDD。
"""

from __future__ import annotations

from orchestration.diagnosis_engine import DiagnosisParams, diagnose, load_diagnosis_params
from orchestration.schema import Diagnosis

PARAMS = DiagnosisParams()  # PRD §7 默认值


def _envelope(
    *,
    final_epe=10.4,
    best_epe=10.4,
    train_curve=None,
    eval_curve=None,
    per_testcase=None,
    experiment_id="EXP-0060",
) -> dict:
    """信封工厂：缺省构建可分类的基线信封。"""
    env = {
        "experiment_id": experiment_id,
        "seed": 2026,
        "epochs": 10,
        "train_loss_curve": train_curve if train_curve is not None else [1.0, 0.9, 0.8, 0.7, 0.6],
        "eval_metric_curve": eval_curve if eval_curve is not None else [
            {"epoch": i, "L2": 1000.0, "PVB": 100.0, "EPE": e} for i, e in enumerate(range(1, 11), 1)
        ],
        "final": {"L2": 1000.0, "PVB": 100.0, "EPE": final_epe},
        "best": {"L2": 1000.0, "PVB": 100.0, "EPE": best_epe},
        "per_testcase": per_testcase if per_testcase is not None else [
            {"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 10.4} for i in range(1, 11)
        ],
    }
    return env


# --------------------------------------------------------------------------- #
# 前置信号构造 helper
# --------------------------------------------------------------------------- #


def _overfit_train_curve() -> list[float]:
    """train 持续下降 + 不回升 + best 前有实质学习（过拟合典型形态）。"""
    return [1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1]


def _lr_overshoot_train_curve() -> list[float]:
    """train 先降后猛回升（LR 过大典型形态，Q18 显式排除过拟合）。"""
    return [1.0, 0.8, 0.5, 0.3, 0.6, 0.9, 1.2, 1.5, 1.8, 2.0]


def _flat_train_curve() -> list[float]:
    """train 走平（收敛平台，Q18 显式不判过拟合）。"""
    return [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5]


# --------------------------------------------------------------------------- #
# INSUFFICIENT_EVIDENCE（优先级最高）
# --------------------------------------------------------------------------- #


class TestInsufficientEvidence:
    def test_missing_train_curve(self):
        env = _envelope()
        del env["train_loss_curve"]
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode == "INSUFFICIENT_EVIDENCE"

    def test_missing_final(self):
        env = _envelope()
        del env["final"]
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode == "INSUFFICIENT_EVIDENCE"

    def test_missing_eval_curve_is_not_insufficient_if_best_given(self):
        # eval_metric_curve 非硬性（best 已提供）→ 不判 INSUFFICIENT，走退化判定
        env = _envelope(final_epe=11.0, best_epe=10.4)
        env.pop("eval_metric_curve", None)
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode != "INSUFFICIENT_EVIDENCE"


# --------------------------------------------------------------------------- #
# OVERFITTING（四证据 AND）
# --------------------------------------------------------------------------- #


class TestOverfitting:
    def test_classic_overfit(self):
        env = _envelope(
            final_epe=12.0,          # final 劣于 best
            best_epe=10.4,
            train_curve=_overfit_train_curve(),   # train 持续下降
            eval_curve=[{"epoch": i, "L2": 1000.0, "PVB": 100.0, "EPE": e}
                        for i, e in enumerate([10.0, 10.1, 10.2, 10.3, 10.4, 10.6, 10.8, 11.0, 11.5, 12.0], 1)],
        )
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode == "OVERFITTING"
        # 四证据命中 → 高置信度
        assert d.findings[0].confidence >= 0.7

    def test_lr_overshoot_not_overfit(self):
        # train 回升（LR 过大）→ 不判 OVERFITTING（Q18 显式排除）
        env = _envelope(final_epe=12.0, best_epe=10.4, train_curve=_lr_overshoot_train_curve())
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode != "OVERFITTING"
        assert d.failure_mode in {"UNKNOWN", "SEED_NOISE", "PATTERN_REGRESSION"}

    def test_flat_train_not_overfit(self):
        # train 走平（收敛平台）→ 不判 OVERFITTING（Q18 显式不判）
        env = _envelope(final_epe=12.0, best_epe=10.4, train_curve=_flat_train_curve())
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode != "OVERFITTING"

    def test_no_final_worse_not_overfit(self):
        # final 未劣于 best → 非过拟合
        env = _envelope(final_epe=10.0, best_epe=10.4, train_curve=_overfit_train_curve())
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode != "OVERFITTING"

    def test_conflicting_overfit_and_pattern_signals_resolves_overfit(self):
        # PRD 测试表强制：冲突信号 → 单标签 dominant 裁决。
        # 同时满足过拟合四证据（train 降 + final_worse + 未回升 + best 前有学习）
        # 和 PATTERN 集中退化（top 5% 贡献 100%）→ 按 Q18 判定序 OVERFITTING 优先。
        per_testcase = [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 10.0}
                        for i in range(1, 96)]
        per_testcase += [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 60.0}
                         for i in range(96, 101)]
        eval_curve = [{"epoch": i, "L2": 1000.0, "PVB": 100.0, "EPE": e}
                      for i, e in enumerate([10.0, 10.1, 10.2, 10.3, 10.4, 10.6, 10.8, 11.0, 11.5, 12.0], 1)]
        env = _envelope(
            final_epe=12.0, best_epe=10.4,
            train_curve=_overfit_train_curve(),
            eval_curve=eval_curve,
            per_testcase=per_testcase,
        )
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode == "OVERFITTING"  # 判定序：OVERFITTING 先于 PATTERN_REGRESSION

    def test_no_learned_before_best_not_overfit(self):
        # best 前无实质学习（train 前段持平）：best checkpoint 落在 epoch 5，
        # 而 train[:4] 全为 1.0 → learned_before_best=False → 非过拟合
        train = [1.0, 1.0, 1.0, 1.0, 1.0, 0.8, 0.6, 0.4, 0.2, 0.1]
        eval_curve = [{"epoch": i, "L2": 1000.0, "PVB": 100.0, "EPE": e}
                      for i, e in enumerate([11.0, 10.8, 10.6, 10.5, 10.4, 10.6, 10.8, 11.0, 11.5, 12.0], 1)]
        env = _envelope(final_epe=12.0, best_epe=10.4, train_curve=train, eval_curve=eval_curve)
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode != "OVERFITTING"

    def test_overfit_detected_when_train_curve_downsampled(self):
        # 回归修复（review MEDIUM1）：>500 epoch 时 train 曲线被降采样到 500 点
        # （eval 曲线保持全量），best checkpoint 落在降采样后的曲线长度之外。
        # 旧实现 best_epoch > len(curve) → guard 静默失败 → learned_before_best=False
        # → 过拟合永不可达。修复后 best_epoch 应映射到降采样空间。
        epochs = 600
        # train 曲线降采样到 100 点（模拟 Q17 的 500 点上限降采样）——持续下降
        train_ds = [1.0 - 0.9 * (i / 99) for i in range(100)]
        # eval 曲线全量 600 点：best 落在 epoch 520，此后 eval 恶化
        eval_curve = []
        for ep in range(1, epochs + 1):
            if ep < 520:
                epe = 10.0 + (520 - ep) * 0.01  # 训练期改善
            else:
                epe = 10.0 + (ep - 520) * 0.05   # best 后恶化
            eval_curve.append({"epoch": ep, "L2": 1000.0, "PVB": 100.0, "EPE": epe})
        env = {
            "experiment_id": "EXP-0061", "seed": 2026, "epochs": epochs,
            "train_loss_curve": train_ds,
            "eval_metric_curve": eval_curve,
            "final": {"L2": 1000.0, "PVB": 100.0, "EPE": 14.0},
            "best": {"L2": 1000.0, "PVB": 100.0, "EPE": 10.0},
        }
        d = diagnose(envelope=env, baseline={"EPE": 9.5}, params=PARAMS)
        assert d.failure_mode == "OVERFITTING"


# --------------------------------------------------------------------------- #
# PATTERN_REGRESSION（top 5% 贡献 ≥ 60%）
# --------------------------------------------------------------------------- #


class TestPatternRegression:
    def test_top_few_testcases_dominate(self):
        # 100 个 testcase，top 5 个贡献全部退化量 → PATTERN_REGRESSION。
        # 用走平 train 曲线（无 overfit 信号），确保不被 OVERFITTING 短路（Q18 判定序）。
        per_testcase = []
        for i in range(1, 96):
            per_testcase.append({"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 10.0})
        # top 5 个 EPE 高（退化集中，相对 baseline 10.0）
        per_testcase += [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 60.0}
                         for i in range(96, 101)]
        env = _envelope(
            final_epe=12.0, best_epe=10.4,
            per_testcase=per_testcase,
            train_curve=_flat_train_curve(),
        )
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode == "PATTERN_REGRESSION"

    def test_even_degradation_not_pattern(self):
        # 退化均匀分布 → 非 PATTERN_REGRESSION（走平 train 排除 overfit 干扰）
        per_testcase = [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 12.0}
                        for i in range(1, 101)]
        env = _envelope(
            final_epe=12.0, best_epe=10.4, per_testcase=per_testcase,
            train_curve=_flat_train_curve(),
        )
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode != "PATTERN_REGRESSION"

    def test_top_fraction_parameterized(self):
        # LOW-4（review）：top 比例参数化——top_fraction 决定取多少退化最大的 testcase。
        # 数据：退化集中在 top 3 个 testcase（各 20），其余 97 个 EPE=baseline（退化 0）。
        #   top_fraction=0.01 → top 1 个，贡献 20/60 = 33% < 60% → 不 PATTERN
        #   top_fraction=0.10 → top 10 个（含全部 3 个退化），贡献 100% ≥ 60% → PATTERN
        # 同一数据，仅 top_fraction 不同 → 判定不同，验证参数化生效。
        per_testcase = [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 30.0}
                        for i in range(1, 4)]
        per_testcase += [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 10.0}
                         for i in range(4, 101)]
        env = _envelope(
            final_epe=12.0, best_epe=10.4, per_testcase=per_testcase,
            train_curve=_flat_train_curve(),
        )
        params_small = DiagnosisParams(pattern_top_fraction=0.01)   # top 1 个 → 33%
        params_large = DiagnosisParams(pattern_top_fraction=0.10)   # top 10 个 → 100%
        d_small = diagnose(envelope=env, baseline={"EPE": 10.0}, params=params_small)
        d_large = diagnose(envelope=env, baseline={"EPE": 10.0}, params=params_large)
        assert d_small.failure_mode != "PATTERN_REGRESSION"
        assert d_large.failure_mode == "PATTERN_REGRESSION"

    def test_pattern_requires_baseline_primary(self):
        # 回归修复（review MEDIUM2）：baseline 缺主指标时不得用 final 捏造基准。
        # 缺字段=信号（Q2）→ 应判 INSUFFICIENT_EVIDENCE 而非 PATTERN_REGRESSION。
        per_testcase = [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 10.0}
                        for i in range(1, 96)]
        per_testcase += [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 60.0}
                         for i in range(96, 101)]
        env = _envelope(
            final_epe=12.0, best_epe=10.4, per_testcase=per_testcase,
            train_curve=_flat_train_curve(),
        )
        d = diagnose(envelope=env, baseline={"L2": 1000.0}, params=PARAMS)  # 缺 EPE
        assert d.failure_mode == "INSUFFICIENT_EVIDENCE"

    def test_pattern_requires_degradation(self):
        # 回归修复（review MEDIUM2）：PATTERN 是无退化门槛的唯一分支——
        # 实验整体改善（final 优于 best）时即使 testcase 集中也不得判 PATTERN_REGRESSION。
        per_testcase = [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 9.0}
                        for i in range(1, 96)]
        per_testcase += [{"idx": i, "L2": 1000.0, "PVB": 100.0, "EPE": 30.0}
                         for i in range(96, 101)]
        env = _envelope(
            final_epe=9.5, best_epe=10.4,  # final 优于 best → 无退化
            per_testcase=per_testcase, train_curve=_flat_train_curve(),
        )
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode != "PATTERN_REGRESSION"


# --------------------------------------------------------------------------- #
# SEED_NOISE（|Δ| < band 且无其他信号）
# --------------------------------------------------------------------------- #


class TestSeedNoise:
    def test_small_degradation_within_band(self):
        # final vs baseline 退化 1%（< band 2%）→ SEED_NOISE
        env = _envelope(final_epe=10.1, best_epe=10.4, train_curve=_overfit_train_curve())
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode == "SEED_NOISE"

    def test_small_degradation_below_threshold_not_seed_noise(self):
        # 无主指标退化（final == baseline）→ 无退化，不判 SEED_NOISE
        env = _envelope(final_epe=10.0, best_epe=10.4, train_curve=_overfit_train_curve())
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode != "SEED_NOISE"


# --------------------------------------------------------------------------- #
# UNKNOWN / 结构
# --------------------------------------------------------------------------- #


class TestUnknownAndStructure:
    def test_unknown_when_regression_but_no_signal(self):
        # 退化 20% + train 走平 → 无信号 → UNKNOWN
        env = _envelope(final_epe=12.0, best_epe=10.4, train_curve=_flat_train_curve())
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode == "UNKNOWN"

    def test_returns_schema_diagnosis(self):
        d = diagnose(envelope=_envelope(), baseline={"EPE": 10.0}, params=PARAMS)
        assert isinstance(d, Diagnosis)
        assert d.experiment_id == "EXP-0060"

    def test_findings_carry_evidence_and_confidence(self):
        env = _envelope(
            final_epe=12.0, best_epe=10.4, train_curve=_overfit_train_curve(),
        )
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert len(d.findings) >= 1
        for f in d.findings:
            assert 0.0 <= f.confidence <= 1.0
            assert isinstance(f.evidence, list)


class TestParameterizedPrimary:
    """LOW-3（review）：primary_metric 参数化，保持通用纯函数声明（跨域可复用）。"""

    def test_custom_primary_metric_classifies(self):
        # 用非 EPE 指标做主指标：过拟合形态仍应判 OVERFITTING
        env = {
            "experiment_id": "EXP-0070", "seed": 7, "epochs": 10,
            "train_loss_curve": [1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1],
            "eval_metric_curve": [{"epoch": i, "L2": 1000.0, "PVB": 100.0, "loss": e}
                                  for i, e in enumerate([0.9, 0.8, 0.7, 0.6, 0.5, 0.55, 0.6, 0.7, 0.85, 1.0], 1)],
            "final": {"loss": 1.0},
            "best": {"loss": 0.5},
        }
        d = diagnose(envelope=env, baseline={"loss": 0.4}, params=PARAMS, primary_metric="loss")
        assert d.failure_mode == "OVERFITTING"

    def test_default_primary_is_epe(self):
        # 缺省 primary_metric → EPE（ILT 领域定案）
        env = _envelope(final_epe=12.0, best_epe=10.4, train_curve=_overfit_train_curve())
        d = diagnose(envelope=env, baseline={"EPE": 10.0}, params=PARAMS)
        assert d.failure_mode == "OVERFITTING"


# --------------------------------------------------------------------------- #
# 参数加载（PRD §7 diagnosis 段）
# --------------------------------------------------------------------------- #


class TestLoadDiagnosisParams:
    def test_defaults_from_prd_when_yaml_missing(self, tmp_path):
        p = load_diagnosis_params(tmp_path / "no_such.yaml")
        assert p == DiagnosisParams()

    def test_loads_custom_values(self, tmp_path):
        y = tmp_path / "ai_ilt.yaml"
        y.write_text(
            "diagnosis:\n"
            "  seed_noise_band: 0.05\n"
            "  max_attribution_rounds: 5\n",
            encoding="utf-8",
        )
        p = load_diagnosis_params(y)
        assert p.seed_noise_band == 0.05
        assert p.max_attribution_rounds == 5
        # 未覆盖的键回退默认值
        assert p.pattern_top_decile_contribution == 0.60

    def test_loads_from_real_policy(self):
        p = load_diagnosis_params()  # policies/domain/ai_ilt.yaml
        assert p.seed_noise_band == 0.02
        assert p.overfit_eval_worsening_k == 5
