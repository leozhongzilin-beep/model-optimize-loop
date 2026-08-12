"""learn — 经验记录与检索 (grill-me 定案 + M6 归因知识沉淀)。

记录 (learn): 决策引擎接受后调用，追加 memory/experience.jsonl 一行。

触发矩阵:
  - KEEP_AS_BEST            → confirmed=true（超参或已多 seed 确认的结构改动）
  - KEEP_AS_CANDIDATE       → primary_regressed=true（trade_rule 接受的 Pareto 结果）
  - RUN_CONFIRMATION        → 仅当 seed_controlled (cur.seed == parent.seed) 记录，改进/恶化都记
  - ROLLBACK                → 记录明显恶化/失败的负面知识（M4：outcome=negative + rolled_back=true，
                              该方向已被回滚，供 match_experience 检索"别重试"；无主指标仍记）。
                              M6：REVISION_PACKAGE 对策包 → is_revision + attribution_round + 三字段
  - REJECT                  → 仅归因预算耗尽（attribution_budget_exhausted_discard）记录负面经验
                              （O1 方向舍弃，附"对策+效果"，Q10/Q12）；其余 REJECT 不记录
  - REQUEST_HUMAN_REVIEW    → 不记录（待人工审查的未验证结果——L3/L4 晋级待审或"指标改善但假设证伪"；
                              评审通过前不当作确认知识，避免污染 match_experience）

M6 三字段（Q12）：failure_mode / root_direction / pattern 随诊断落库；负面经验带对策（change）与
效果（delta_rel），供 match_experience 按 failure_mode 主键检索"该根因过去的最优对策"。

检索 (match_experience): 传 failure_mode → 结构化检索（主键过滤 → 按对策效果降序 → 最优对策第一）；
不传 → 旧行为（metric 标签过滤 → 诊断文本词重叠排序）。负面经验与正面经验同权返回，outcome 字段区分。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from orchestration.decision_engine import ATTRIBUTION_EXHAUSTED_REASON, relative_change
from orchestration.schema import Candidate, Decision, Diagnosis, ResearchGoal, utcnow_iso

# --------------------------------------------------------------------------- #
# 经验文件
# --------------------------------------------------------------------------- #


def default_experience_file(framework_root: str | Path | None = None) -> Path:
    root = Path(framework_root) if framework_root else Path(__file__).resolve().parents[1]
    return root / "memory" / "experience.jsonl"


def load_experiences(experience_file: str | Path | None = None) -> list[dict]:
    p = Path(experience_file) if experience_file else default_experience_file()
    if not p.exists():
        return []
    records = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # 跳过损坏行（不静默吞掉，但经验文件容错）
    return records


def _append(experience_file: Path, record: dict) -> None:
    experience_file.parent.mkdir(parents=True, exist_ok=True)
    with experience_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- #
# 记录
# --------------------------------------------------------------------------- #


def _same_seed_as_parent(candidate: Candidate, registry) -> bool:
    """seed_controlled 判定：当前实验与父实验使用同一 seed。"""
    try:
        cur = registry.get_experiment(candidate.experiment_id)
        if not cur or cur.get("seed") is None or not candidate.parent_run_id:
            return False
        par = registry.get_experiment(candidate.parent_run_id)
        if not par or par.get("seed") is None:
            return False
        return cur["seed"] == par["seed"]
    except Exception:
        return False


def learn(
    *,
    candidate: Candidate,
    result: dict[str, float],
    baseline: dict[str, float],
    decision: Decision,
    goal: ResearchGoal,
    registry,
    experience_file: str | Path | None = None,
    diagnosis: Diagnosis | None = None,
    root_direction: str | None = None,
    pattern: str | None = None,
    attribution_rounds: int = 0,
    # M7: Mechanism memory fields
    mechanism: str | None = None,
    mechanism_evidence: list[str] | None = None,
    mechanism_confidence: float | None = None,
    affected_stage: str | None = None,
    affected_patterns: list[str] | None = None,
    diagnostic_signature: dict | None = None,
    hypothesis_id: str | None = None,
    symptom: str | None = None,
    counter_evidence: list[str] | None = None,
) -> dict | None:
    """按触发矩阵决定是否记录经验。返回写入的记录；未记录返回 None。

    接受路径（KEEP_AS_BEST / KEEP_AS_CANDIDATE / 同 seed 受控 RUN_CONFIRMATION）+ 明显恶化
    ROLLBACK + 归因预算耗尽 REJECT（O1 方向舍弃，附"对策+效果"）。
    普通 REJECT 与 REQUEST_HUMAN_REVIEW（待人工审查的未验证结果）不记录。

    M6 入参：diagnosis（failure_mode 主键）/ root_direction / pattern（三字段落库，Q12）；
    attribution_rounds 供耗尽负面经验记录已消耗轮次。
    """
    is_reject = decision.decision == "REJECT"
    exhausted = is_reject and decision.reason == ATTRIBUTION_EXHAUSTED_REASON
    # M4: REJECT experiments are recorded as negative knowledge
    # (preventing the system from re-exploring failed directions)
    if decision.decision == "REQUEST_HUMAN_REVIEW":
        return None  # unverified results don't pollute experience pool

    is_rollback = decision.decision == "ROLLBACK"

    confirmed = decision.decision == "KEEP_AS_BEST"
    primary_regressed = decision.decision == "KEEP_AS_CANDIDATE"
    seed_controlled = False
    if decision.decision == "RUN_CONFIRMATION":
        seed_controlled = _same_seed_as_parent(candidate, registry)
        if not seed_controlled:
            return None  # 非受控单 seed（纯运气样本）不记录

    primary = goal.primary_metric
    prim_r = result.get(primary.name)
    prim_b = baseline.get(primary.name)
    # 回滚路径无主指标（run 失败）仍记录负面方向；delta_rel 缺失标 None。
    if prim_r is not None and prim_b is not None:
        delta = relative_change(prim_r, prim_b, primary.direction)
        delta_rel = round(delta, 6)
    else:
        if not (is_rollback or exhausted):
            return None  # 非回滚/非耗尽路径无主指标不记录
        delta_rel = None

    # 方向语义（未改善=negative）与处置语义（已回滚/已耗尽）分两轴建模：
    # outcome 沿用 negative；rolled_back 标记"该方向已被撤销"；attribution_exhausted 标记
    # "归因预算耗尽被舍弃"（O1）——两者都是负面经验，供 match_experience 检索"别重试"。
    # run_ok: whether primary metric is available
    run_ok = prim_r is not None

    if is_rollback:
        outcome = "invalid" if not run_ok else (
            "resource_failure" if (decision.reason and "OOM" in str(decision.reason))
            else "negative"
        )
    elif exhausted:
        outcome = "negative"
    elif is_reject:
        # REJECT with valid metrics = reliable negative evidence
        outcome = "negative" if run_ok else "inconclusive"
    elif delta is not None and delta > 0:
        outcome = "positive"
    elif delta is not None and delta <= 0:
        outcome = "negative"
    else:
        outcome = "inconclusive"

    # M6 三字段（Q12）：failure_mode 主键 / root_direction / pattern。
    # 优先级：显式入参 > 决策携带（REVISION_PACKAGE next_experiment 内嵌 failure_mode/root_direction）
    #          > 诊断派生（pattern←summary）。
    # 决策携带兜底（code-review MEDIUM-1）：调用方只透传决策（如从 active_run.json 重放 REVISION_PACKAGE）
    # 而未传 Diagnosis 对象时，failure_mode/root_direction 仍从 next_experiment 恢复，检索不丢主键。
    nx = decision.next_experiment or {}
    fm = (diagnosis.failure_mode if diagnosis is not None else None) or nx.get("failure_mode")
    rev_dir = root_direction or nx.get("root_direction")
    pat = pattern or (diagnosis.summary if diagnosis is not None else None)

    exp_file = Path(experience_file) if experience_file else default_experience_file()
    existing = load_experiences(exp_file)
    seq = sum(1 for r in existing if r.get("experiment_id") == candidate.experiment_id) + 1

    record = {
        "experience_id": f"{candidate.experiment_id}#{seq}",
        "experiment_id": candidate.experiment_id,
        "metric": primary.name,
        "direction": primary.direction,
        "delta_rel": delta_rel,
        "pattern": pat,
        "failure_mode": fm,
        "root_direction": rev_dir,
        "is_revision": bool(nx.get("is_revision")),
        # 耗尽 REJECT 不带 next_experiment → attribution_round 为 None；消耗轮次由
        # attribution_rounds 表示（LOW-3：耗尽本身是舍弃决策，非第 N 轮 revision，语义自洽）
        "attribution_round": nx.get("attribution_round"),
        "attribution_rounds": attribution_rounds,
        "attribution_exhausted": exhausted,
        "change_type": candidate.type,
        "change": (candidate.hypothesis_block.change if candidate.hypothesis_block else "")
        or candidate.description,
        "diagnosis": (candidate.hypothesis_block.diagnosis if candidate.hypothesis_block else ""),
        "outcome": outcome,
        "decision": decision.decision,
        "reason": decision.reason,
        "rolled_back": is_rollback,
        "confirmed": confirmed,
        "seed_controlled": seed_controlled,
        "primary_regressed": primary_regressed,
        "created_at": utcnow_iso(),
        # M7: Mechanism memory fields
        "mechanism": mechanism,
        "mechanism_evidence": mechanism_evidence or [],
        "mechanism_confidence": mechanism_confidence,
        "affected_stage": affected_stage,
        "affected_patterns": affected_patterns or [],
        "diagnostic_signature": diagnostic_signature or {},
        "hypothesis_id": hypothesis_id,
        "symptom": symptom,
        "counter_evidence": counter_evidence or [],
    }
    _append(exp_file, record)
    return record


# --------------------------------------------------------------------------- #
# 检索
# --------------------------------------------------------------------------- #


def _tokens(text: str) -> set[str]:
    toks = set(re.findall(r"[A-Za-z0-9_]{2,}", text.lower()))
    return {t for t in toks if not t.isdigit()}


def _overlap_score(query: str, diagnosis: str) -> float:
    a, b = _tokens(query), _tokens(diagnosis)
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def match_experience(
    *,
    metric: str | None = None,
    change_type: str | None = None,
    diagnosis_text: str = "",
    failure_mode: str | None = None,
    root_direction: str | None = None,
    top_k: int = 5,
    experience_file: str | Path | None = None,
) -> list[dict]:
    """经验检索。传 failure_mode → 结构化检索；不传 → 旧行为（标签过滤 + 词重叠排序）。

    - **结构化检索**（M6，Q12）：failure_mode 为**主键**过滤（根因跨指标语义一致，metric 可选），
      按"对策效果"降序——正面对策（delta_rel>0）优先、最优对策排第一；全负面时最不差的在前。
      match_score 仍计算（兼容旧契约），但排序不依赖它。
    - **旧行为**：metric 标签过滤（[+change_type]）→ 诊断文本词重叠排序 → Top-K + match_score。

    负面经验与正面经验同权返回，靠 outcome / rolled_back / attribution_exhausted 字段区分。
    """
    records = load_experiences(experience_file)

    def score(r: dict) -> float:
        return round(_overlap_score(diagnosis_text, r.get("diagnosis", "")), 4)

    if failure_mode is not None:
        # M6 结构化检索：failure_mode 主键 + 可选 metric/change_type/root_direction 过滤
        candidates = [r for r in records if r.get("failure_mode") == failure_mode]
        if metric:
            candidates = [r for r in candidates if r.get("metric") == metric]
        if root_direction:
            candidates = [r for r in candidates if r.get("root_direction") == root_direction]
        if change_type:
            candidates = [r for r in candidates if r.get("change_type") == change_type]

        def effect_key(r: dict) -> tuple[int, float, str]:
            delta = r.get("delta_rel")
            if delta is None:
                return (0, float("-inf"), r.get("created_at", ""))
            # 正面对策（改善）优先；同极性按效果降序（最优对策/最不差在前）
            return (1 if delta > 0 else 0, delta, r.get("created_at", ""))

        candidates.sort(key=effect_key, reverse=True)
        return [{**r, "match_score": score(r)} for r in candidates[:top_k]]

    # 旧行为：metric 标签过滤（[+change_type]）→ 诊断词重叠排序
    if metric:
        candidates = [r for r in records if r.get("metric") == metric]
    else:
        candidates = list(records)
    if change_type:
        candidates = [r for r in candidates if r.get("change_type") == change_type]

    def key(r: dict) -> tuple[float, str]:
        return (score(r), r.get("created_at", ""))

    candidates.sort(key=key, reverse=True)
    return [{**r, "match_score": score(r)} for r in candidates[:top_k]]


__all__ = [
    "learn",
    "match_experience",
    "load_experiences",
    "default_experience_file",
    "main",
]


def main(argv: list[str] | None = None) -> int:
    """CLI: 确定性经验检索入口（Round 0 初始诊断→经验匹配）。

    用法：
      python -m orchestration.learn --diagnose "<症状串>" [--top-k 5] [--metric EPE] [--change-type X] [--json]
      python -m orchestration.learn --failure-mode OVERFITTING [--root-direction overfitting_revision] [--json]

    --diagnose 留空时退化为按最新 top-k 返回（与 context_builder 自动注入一致）；
    --failure-mode 触发 M6 结构化检索（failure_mode 主键，按对策效果排序 → 最优对策第一）；
    --json 输出机器可读 JSON（kickoff Round 0 强制调用入口）。
    """
    import argparse

    parser = argparse.ArgumentParser(
        description="match_experience CLI — Round 0 初始诊断→经验匹配（kickoff 强制调用）"
    )
    parser.add_argument("--diagnose", default="", help="诊断症状文本（驱动词重叠打分；留空则按最新 top-k）")
    parser.add_argument("--failure-mode", default=None, help="M6 结构化检索主键（如 OVERFITTING）")
    parser.add_argument("--root-direction", default=None, help="可选 root_direction 过滤（结构化检索时）")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--metric", default=None, help="可选 metric 过滤（结构化检索；旧行为默认 EPE）")
    parser.add_argument("--change-type", default=None, help="可选 change_type 过滤")
    parser.add_argument("--json", action="store_true", help="JSON 输出（供脚本消费）")
    args = parser.parse_args(argv)

    # M6：--failure-mode → 结构化检索；否则旧行为（metric 默认 EPE）
    metric = args.metric if (args.failure_mode or args.metric) else "EPE"
    hits = match_experience(
        metric=metric,
        change_type=args.change_type,
        diagnosis_text=args.diagnose,
        failure_mode=args.failure_mode,
        root_direction=args.root_direction,
        top_k=args.top_k,
    )
    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
        return 0
    if not hits:
        print("No matched experiences.")
        return 0
    for i, h in enumerate(hits, 1):
        tag = "确认" if h.get("confirmed") else ("受控" if h.get("seed_controlled") else "单seed")
        if h.get("rolled_back"):
            tag = "回滚"
        neg = "负面" if h.get("outcome") == "negative" else ("Pareto" if h.get("primary_regressed") else "正面")
        print(f"[{i}] {h.get('change_type', '?')} [{tag}/{neg}] match={h.get('match_score', 0):.2f}")
        print(f"    diagnosis: {h.get('diagnosis', '')}")
        print(f"    change:    {h.get('change', '')}")
        if h.get("reason"):
            print(f"    reason:    {h.get('reason')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
