"""learn — 经验记录与检索 (grill-me 定案)。

记录 (learn): 决策引擎接受后调用，追加 memory/experience.jsonl 一行。

触发矩阵:
  - KEEP_AS_BEST            → confirmed=true（超参或已多 seed 确认的结构改动）
  - KEEP_AS_CANDIDATE       → primary_regressed=true（trade_rule 接受的 Pareto 结果）
  - RUN_CONFIRMATION        → 仅当 seed_controlled (cur.seed == parent.seed) 记录，改进/恶化都记
  - ROLLBACK                → 记录明显恶化/失败的负面知识（M4：outcome=negative + rolled_back=true，
                              该方向已被回滚，供 match_experience 检索"别重试"；无主指标仍记）
  - REJECT                  → 不记录（持平/微小波动/证伪但无害）
  - REQUEST_HUMAN_REVIEW    → 不记录（待人工审查的未验证结果——L3/L4 晋级待审或"指标改善但假设证伪"；
                              评审通过前不当作确认知识，避免污染 match_experience）

检索 (match_experience): 标签过滤 (metric [+change_type]) → 诊断文本词重叠排序 → Top-K + match_score。
负面经验与正面经验同权返回，但 outcome 字段区分。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from orchestration.decision_engine import relative_change
from orchestration.schema import Candidate, Decision, ResearchGoal, utcnow_iso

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
) -> dict | None:
    """按触发矩阵决定是否记录经验。返回写入的记录；未记录返回 None。

    接受路径（KEEP_AS_BEST / KEEP_AS_CANDIDATE / 同 seed 受控 RUN_CONFIRMATION）+ 明显恶化 ROLLBACK。
    REJECT 与 REQUEST_HUMAN_REVIEW（待人工审查的未验证结果）不记录。
    """
    if decision.decision in {"REJECT", "REQUEST_HUMAN_REVIEW"}:
        return None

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
        if not is_rollback:
            return None  # 非回滚路径无主指标不记录
        delta_rel = None

    # 方向语义（未改善=negative）与处置语义（已回滚）分两轴建模（M4 定案）：
    # outcome 沿用 negative；rolled_back 标记"该方向已被撤销"，可与 Pareto/受控 negative 区分。
    outcome = "negative" if is_rollback else ("positive" if delta > 0 else "negative")

    exp_file = Path(experience_file) if experience_file else default_experience_file()
    existing = load_experiences(exp_file)
    seq = sum(1 for r in existing if r.get("experiment_id") == candidate.experiment_id) + 1

    record = {
        "experience_id": f"{candidate.experiment_id}#{seq}",
        "experiment_id": candidate.experiment_id,
        "metric": primary.name,
        "direction": primary.direction,
        "delta_rel": delta_rel,
        "pattern": None,  # v1 留空，待评测 per-testcase 输出后启用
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
    metric: str,
    change_type: str | None = None,
    diagnosis_text: str = "",
    top_k: int = 5,
    experience_file: str | Path | None = None,
) -> list[dict]:
    """标签过滤 (metric [+change_type]) → 诊断词重叠排序 → Top-K + match_score。

    负面经验与正面经验同权返回，靠 outcome 字段区分。
    """
    records = load_experiences(experience_file)
    candidates = [r for r in records if r.get("metric") == metric]
    if change_type:
        candidates = [r for r in candidates if r.get("change_type") == change_type]

    def key(r: dict) -> tuple[float, str]:
        return (_overlap_score(diagnosis_text, r.get("diagnosis", "")), r.get("created_at", ""))

    candidates.sort(key=key, reverse=True)
    out = []
    for r in candidates[:top_k]:
        out.append({**r, "match_score": round(_overlap_score(diagnosis_text, r.get("diagnosis", "")), 4)})
    return out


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

    --diagnose 留空时退化为按最新 top-k 返回（与 context_builder 自动注入一致）；
    --json 输出机器可读 JSON（kickoff Round 0 强制调用入口）。
    """
    import argparse

    parser = argparse.ArgumentParser(
        description="match_experience CLI — Round 0 初始诊断→经验匹配（kickoff 强制调用）"
    )
    parser.add_argument("--diagnose", default="", help="诊断症状文本（驱动词重叠打分；留空则按最新 top-k）")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--metric", default="EPE")
    parser.add_argument("--change-type", default=None, help="可选 change_type 过滤")
    parser.add_argument("--json", action="store_true", help="JSON 输出（供脚本消费）")
    args = parser.parse_args(argv)

    hits = match_experience(
        metric=args.metric,
        change_type=args.change_type,
        diagnosis_text=args.diagnose,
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
