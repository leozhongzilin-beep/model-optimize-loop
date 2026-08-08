"""change_report — 修改报告程序化生成 (M3, PRD scope 7/8) + M7 归因回填。

每轮代码/配置改动自动生成一条报告（为何改 / 预期结果 / 改动点），
决策后回填结果（decision/reason/evidence/delta_rel）。M7（Q15）额外回填归因结论：
failure_mode / root_direction / 人类可读一行归因摘要，使"归因结论可追溯"。

存储：
  - CHANGE_REPORT.jsonl  结构化追加（append-only；backfill 只重写单条）
  - CHANGE_REPORT.md     人类可读渲染（随时可查看，会话中重写）
默认位置在框架根（PRD 定案），构造函数可注入路径（测试隔离）。
"""

from __future__ import annotations

import json
from pathlib import Path

from orchestration._common import write_text_atomic
from orchestration.decision_engine import relative_change
from orchestration.schema import Diagnosis, utcnow_iso

STATUS_PENDING = "PENDING_RESULT"
STATUS_BACKFILLED = "RESULT_BACKFILLED"


def _fmt(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _attribution_summary(diagnosis: Diagnosis | None, root_direction: str | None,
                         failure_mode: str | None) -> str | None:
    """人类可读一行归因摘要（Q15）：failure_mode + 诊断一句话 + 方向。

    diagnosis 缺省时（仅从 next_experiment 恢复字段的调用方）退化为结构化字段串。
    """
    if diagnosis is not None:
        summary = diagnosis.summary or diagnosis.failure_mode
        line = f"{diagnosis.failure_mode}: {summary}"
        if root_direction:
            line += f" (root_direction={root_direction})"
        return line
    parts = []
    if failure_mode:
        parts.append(f"failure_mode={failure_mode}")
    if root_direction:
        parts.append(f"root_direction={root_direction}")
    return " | ".join(parts) if parts else None


class ChangeReport:
    """修改报告：追加式结构化数据 + 人类可读渲染。"""

    def __init__(self, framework_root: str | Path, report_file: str | Path | None = None):
        self.framework_root = Path(framework_root)
        if report_file is not None:
            self.report_file = Path(report_file)
        else:
            self.report_file = self.framework_root / "CHANGE_REPORT.md"
        self.data_file = self.report_file.with_suffix(".jsonl")

    # ------------------------------------------------------------------ #
    # 读写
    # ------------------------------------------------------------------ #

    def load(self) -> list[dict]:
        if not self.data_file.exists():
            return []
        entries = []
        for line in self.data_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # 损坏行容错跳过（不静默吞掉，但报告文件不阻塞）
        return entries

    def _append(self, entry: dict) -> None:
        self.data_file.parent.mkdir(parents=True, exist_ok=True)
        with self.data_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _rewrite(self, entries: list[dict]) -> None:
        """全量重写（backfill 用）。原子落盘：崩溃不损坏既有累计历史。"""
        text = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)
        write_text_atomic(self.data_file, text)

    # ------------------------------------------------------------------ #
    # 追加：commit/决策时刻调用
    # ------------------------------------------------------------------ #

    def record_commit(
        self,
        *,
        experiment_id: str,
        change_type: str,
        reason: str,
        expected_outcome: dict,
        changed_files: list[str],
        changes: dict,
        hypothesis: str | None = None,
        parent_run_id: str | None = None,
    ) -> dict:
        """改动落盘后追加一条 PENDING_RESULT 报告（为何改/预期/改动点）。"""
        existing = self.load()
        seq = sum(1 for e in existing if e["experiment_id"] == experiment_id) + 1
        entry = {
            "experiment_id": experiment_id,
            "seq": seq,
            "change_type": change_type,
            "reason": reason,
            "expected_outcome": dict(expected_outcome or {}),
            "hypothesis": hypothesis,
            "parent_run_id": parent_run_id,
            "changed_files": list(changed_files or []),
            "changes": dict(changes or {}),
            "status": STATUS_PENDING,
            "result": None,
            "created_at": utcnow_iso(),
        }
        self._append(entry)
        return entry

    def backfill_result(
        self,
        *,
        experiment_id: str,
        decision,
        result: dict | None = None,
        baseline: dict | None = None,
        goal=None,
        diagnosis: Diagnosis | None = None,
        root_direction: str | None = None,
    ) -> dict | None:
        """决策后回填最新一条待回填(PENDING)报告的结果。

        M7（Q15）：额外回填归因结论 —— failure_mode / root_direction / 人类可读一行归因摘要。
        diagnosis 缺省时从 decision.next_experiment 恢复 failure_mode/root_direction（与 learn.py
        MEDIUM-1 同源兜底：调用方只透传决策时主键不丢，如从 active_run.json 重放 REVISION_PACKAGE）。
        """
        dec = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else dict(decision)
        nx = dec.get("next_experiment") or {}
        failure_mode = (diagnosis.failure_mode if diagnosis is not None else None) or nx.get("failure_mode")
        rev_dir = root_direction or nx.get("root_direction")

        delta_rel = None
        if result and baseline and goal is not None:
            primary = goal.primary_metric
            pr, pb = result.get(primary.name), baseline.get(primary.name)
            if pr is not None and pb is not None:
                delta = relative_change(pr, pb, primary.direction)
                delta_rel = round(delta, 6)

        entries = self.load()
        # 定位最新一条 PENDING 条目（幂等：已回填的不再重复盖章）。
        idx = next(
            (i for i in range(len(entries) - 1, -1, -1)
             if entries[i]["experiment_id"] == experiment_id
             and entries[i]["status"] == STATUS_PENDING),
            None,
        )
        if idx is None:
            return None  # 未知实验 或 已回填（no-op）
        updated = {
            **entries[idx],
            "status": STATUS_BACKFILLED,
            "result": {
                "decision": dec.get("decision"),
                "reason": dec.get("reason"),
                "evidence": dec.get("evidence") or [],
                "delta_rel": delta_rel,
                "failure_mode": failure_mode,
                "root_direction": rev_dir,
                "attribution_summary": _attribution_summary(diagnosis, rev_dir, failure_mode),
                "created_at": utcnow_iso(),
            },
        }
        entries[idx] = updated
        self._rewrite(entries)
        return updated

    # ------------------------------------------------------------------ #
    # 查询与渲染
    # ------------------------------------------------------------------ #

    def pending(self, experiment_id: str | None = None) -> list[dict]:
        return [
            e for e in self.load()
            if e["status"] == STATUS_PENDING
            and (experiment_id is None or e["experiment_id"] == experiment_id)
        ]

    def write_markdown(self) -> Path:
        """从 jsonl 渲染人类可读 CHANGE_REPORT.md（框架根，PRD 默认位置）。"""
        entries = self.load()
        lines = [
            "# CHANGE REPORT",
            "> 由 `orchestration.change_report.ChangeReport` 自动生成（追加式，追加不覆盖历史）。",
            "> 每条 = 一轮代码/配置改动；决策后回填结果。",
            "",
        ]
        if not entries:
            lines.append("_暂无改动记录。_")
        for e in entries:
            lines.append(f"## {e['experiment_id']} #{e['seq']} · {e.get('change_type', '?')}")
            lines.append(f"- 改动原因: {e.get('reason', '')}")
            lines.append(f"- 预期结果: {_fmt(e.get('expected_outcome'))}")
            lines.append(f"- 改动点: {', '.join(e.get('changed_files') or [])}")
            if e.get("changes"):
                lines.append(f"- changes: {_fmt(e['changes'])}")
            res = e.get("result")
            if res:
                decision_label = res.get("decision", "?")
                lines.append(f"- 结果: **{decision_label}** — {res.get('reason', '')}")
                if res.get("delta_rel") is not None:
                    lines.append(f"- 主指标相对变化: {res['delta_rel']:+.4f}")
                if res.get("attribution_summary"):
                    # M7：一行归因摘要（failure_mode + 诊断一句话 + 方向），人类可读
                    lines.append(f"- 归因: {res['attribution_summary']}")
                if res.get("evidence"):
                    lines.append(f"- evidence: {_fmt(res['evidence'])}")
            else:
                lines.append("- 结果: _待回填_")
            lines.append("")
        self.report_file.write_text("\n".join(lines), encoding="utf-8")
        return self.report_file


__all__ = ["ChangeReport", "STATUS_PENDING", "STATUS_BACKFILLED"]
