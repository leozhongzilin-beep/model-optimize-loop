"""M6: registry — SQLite 实验档案 + events.jsonl 审计 + results.tsv 导出 (PRD §4.3 M6, Spec §19)。

五表：experiments / metrics / artifacts / decisions / resource_usage。
`research_state.json` 与 SQLite 分工：库 = 全部历史/审计；json = 当前工作状态。
"""

from __future__ import annotations

import csv
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from orchestration.schema import ExperimentRecord, utcnow_iso

_SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    parent_id TEXT,
    goal_id TEXT,
    type TEXT,
    status TEXT,
    hypothesis TEXT,
    branch TEXT,
    `commit` TEXT,
    workspace TEXT,
    config TEXT,
    seed INTEGER,
    single_seed INTEGER DEFAULT 0,
    constitution_version TEXT,
    plan_id TEXT,
    plan_version INTEGER,
    stage_id TEXT,
    direction_id TEXT,
    candidate_id TEXT,
    created_at TEXT,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS metrics (
    experiment_id TEXT,
    metric_name TEXT,
    value REAL,
    split TEXT,
    aggregation TEXT,
    evaluator_hash TEXT,
    PRIMARY KEY (experiment_id, metric_name, split, aggregation)
);
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    experiment_id TEXT,
    type TEXT,
    uri TEXT,
    sha256 TEXT,
    size INTEGER,
    retention TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id TEXT,
    decision TEXT,
    reason TEXT,
    evidence TEXT,
    hypothesis_outcome TEXT,
    decided_by TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS resource_usage (
    experiment_id TEXT PRIMARY KEY,
    gpu_hours REAL,
    peak_memory_gb REAL,
    runtime_s REAL,
    energy_optional REAL
);
CREATE TABLE IF NOT EXISTS strategic_reviews (
    review_id TEXT PRIMARY KEY, plan_id TEXT, plan_version INTEGER,
    trigger TEXT, payload TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS plan_revisions (
    proposal_id TEXT PRIMARY KEY, plan_id TEXT, from_version INTEGER,
    to_version INTEGER, status TEXT, payload TEXT, created_at TEXT
);
"""


class Registry:
    def __init__(
        self,
        registry_dir: str | Path,
        db_name: str = "experiments.db",
        events_name: str = "events.jsonl",
        results_name: str = "results.tsv",
    ):
        self.dir = Path(registry_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / db_name
        self.events_path = self.dir / events_name
        self.results_path = self.dir / results_name
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(experiments)")}
        for name, kind in {
            "plan_id": "TEXT", "plan_version": "INTEGER", "stage_id": "TEXT",
            "direction_id": "TEXT", "candidate_id": "TEXT",
        }.items():
            if name not in columns:
                self.conn.execute(f"ALTER TABLE experiments ADD COLUMN {name} {kind}")

    # ------------------------------------------------------------------ #
    # 审计事件（append-only）
    # ------------------------------------------------------------------ #

    def append_event(self, record: dict[str, Any]) -> None:
        """审计日志 (Spec §17.3): timestamp/experiment_id/role/tool/arguments_hash/result_status/duration_ms。"""
        line = {
            "timestamp": record.get("timestamp") or utcnow_iso(),
            "experiment_id": record.get("experiment_id"),
            "role": record.get("role"),
            "tool": record.get("tool"),
            "arguments_hash": record.get("arguments_hash"),
            "result_status": record.get("result_status"),
            "duration_ms": record.get("duration_ms"),
        }
        with self._lock:
            with self.events_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ #
    # 插入
    # ------------------------------------------------------------------ #

    def insert_experiment(self, record: ExperimentRecord) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO experiments
                   (experiment_id, parent_id, goal_id, type, status, hypothesis, branch, `commit`,
                    workspace, config, seed, single_seed, constitution_version,
                    plan_id, plan_version, stage_id, direction_id, candidate_id, created_at, completed_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.experiment_id,
                    record.parent_id,
                    record.goal_id,
                    record.type,
                    record.status,
                    record.hypothesis,
                    record.branch,
                    record.commit,
                    record.workspace,
                    json.dumps(record.config, ensure_ascii=False),
                    record.seed,
                    int(record.single_seed),
                    record.constitution_version,
                    record.plan_id,
                    record.plan_version,
                    record.stage_id,
                    record.direction_id,
                    record.candidate_id,
                    record.created_at,
                    record.completed_at,
                ),
            )
            self.conn.commit()

    def insert_strategic_review(self, review: Any) -> None:
        payload = review.model_dump(mode="json")
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO strategic_reviews VALUES (?,?,?,?,?,?)",
                (review.review_id, review.plan_id, review.plan_version, review.trigger,
                 json.dumps(payload, ensure_ascii=False), review.created_at),
            )
            self.conn.commit()

    def insert_plan_revision(self, proposal: Any, *, to_version: int | None, status: str) -> None:
        payload = proposal.model_dump(mode="json")
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO plan_revisions VALUES (?,?,?,?,?,?,?)",
                (proposal.proposal_id, proposal.plan_id, proposal.from_version, to_version,
                 status, json.dumps(payload, ensure_ascii=False), proposal.created_at),
            )
            self.conn.commit()

    def planning_experiments(self, plan_id: str, since_review_id: str | None = None) -> list[dict]:
        """Return review-ready rows with metrics, decision and resource usage."""
        rows = self.conn.execute(
            "SELECT * FROM experiments WHERE plan_id=? ORDER BY COALESCE(created_at,'')", (plan_id,)
        ).fetchall()
        result: list[dict] = []
        for row in rows:
            item = dict(row)
            item["metrics"] = self.get_metrics(item["experiment_id"])
            decisions = self.decision_history(item["experiment_id"])
            item["decision"] = decisions[-1]["decision"] if decisions else None
            usage = self.conn.execute(
                "SELECT gpu_hours FROM resource_usage WHERE experiment_id=?", (item["experiment_id"],)
            ).fetchone()
            item["gpu_hours"] = usage["gpu_hours"] if usage else 0.0
            result.append(item)
        return result

    def insert_metrics(
        self,
        experiment_id: str,
        metrics: dict[str, float],
        split: str = "test",
        aggregation: str = "mean",
        evaluator_hash: str | None = None,
    ) -> None:
        with self._lock:
            for name, value in metrics.items():
                # metrics 表存标量指标；嵌套结构（per_testcase/finetuned 等）跳过
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
                self.conn.execute(
                    """INSERT OR REPLACE INTO metrics
                       (experiment_id, metric_name, value, split, aggregation, evaluator_hash)
                       VALUES (?,?,?,?,?,?)""",
                    (experiment_id, name, value, split, aggregation, evaluator_hash),
                )
            self.conn.commit()

    def insert_artifact(
        self,
        experiment_id: str,
        artifact_id: str,
        artifact_type: str,
        uri: str,
        sha256: str,
        size: int,
        retention: str = "keep",
    ) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO artifacts
                   (artifact_id, experiment_id, type, uri, sha256, size, retention)
                   VALUES (?,?,?,?,?,?,?)""",
                (artifact_id, experiment_id, artifact_type, uri, sha256, size, retention),
            )
            self.conn.commit()

    def insert_decision(
        self,
        experiment_id: str,
        decision: str,
        reason: str,
        evidence: list[str] | None = None,
        decided_by: str = "decision_engine",
        hypothesis_outcome: str | None = None,
        created_at: str | None = None,
    ) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT INTO decisions
                   (experiment_id, decision, reason, evidence, hypothesis_outcome, decided_by, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    experiment_id,
                    decision,
                    reason,
                    json.dumps(evidence or [], ensure_ascii=False),
                    hypothesis_outcome,
                    decided_by,
                    created_at or utcnow_iso(),
                ),
            )
            self.conn.commit()

    def insert_resource_usage(
        self,
        experiment_id: str,
        gpu_hours: float = 0.0,
        peak_memory_gb: float = 0.0,
        runtime_s: float = 0.0,
        energy_optional: float | None = None,
    ) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO resource_usage
                   (experiment_id, gpu_hours, peak_memory_gb, runtime_s, energy_optional)
                   VALUES (?,?,?,?,?)""",
                (experiment_id, gpu_hours, peak_memory_gb, runtime_s, energy_optional),
            )
            self.conn.commit()

    def update_status(self, experiment_id: str, status: str) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE experiments SET status=? WHERE experiment_id=?",
                (status, experiment_id),
            )
            self.conn.commit()

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #

    def get_experiment(self, experiment_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM experiments WHERE experiment_id=?", (experiment_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_metrics(self, experiment_id: str) -> dict[str, float]:
        rows = self.conn.execute(
            "SELECT metric_name, value FROM metrics WHERE experiment_id=? AND split='test' AND aggregation='mean'",
            (experiment_id,),
        ).fetchall()
        return {r["metric_name"]: r["value"] for r in rows}

    def recent_experiments(self, n: int = 5) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM experiments ORDER BY COALESCE(created_at,'') DESC LIMIT ?", (n,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_lineage(self, experiment_id: str) -> list[str]:
        """父链（含自身）。"""
        chain: list[str] = []
        seen: set[str] = set()
        cur = experiment_id
        while cur and cur not in seen:
            chain.append(cur)
            seen.add(cur)
            row = self.conn.execute(
                "SELECT parent_id FROM experiments WHERE experiment_id=?", (cur,)
            ).fetchone()
            cur = row["parent_id"] if row and row["parent_id"] else None
        return chain

    def completed_experiments(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM experiments WHERE status IN ('COMPLETED','KEEP_AS_BEST','KEEP_AS_CANDIDATE')"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_best(self, goal) -> dict | None:
        """按 goal 主/次指标选出 Best（使用 decision_engine._beats 的 lexicographic 语义）。"""
        from orchestration.decision_engine import _beats

        best: dict | None = None
        best_metrics: dict = {}
        for rec in self.completed_experiments():
            m = self.get_metrics(rec["experiment_id"])
            if goal.primary_metric.name not in m:
                continue
            if best is None or _beats(m, best_metrics, goal):
                best = rec
                best_metrics = m
        return best

    def no_improvement_rounds(self) -> int:
        """从最近决策向前数，连续非 KEEP_AS_BEST 的轮数。"""
        rows = self.conn.execute(
            "SELECT decision FROM decisions ORDER BY id DESC"
        ).fetchall()
        count = 0
        for r in rows:
            if r["decision"] == "KEEP_AS_BEST":
                break
            count += 1
        return count

    def decision_history(self, experiment_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM decisions WHERE experiment_id=? ORDER BY id", (experiment_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ #
    # 导出
    # ------------------------------------------------------------------ #

    def export_tsv(self) -> str:
        """results.tsv：实验 + 指标 + 决策摘要。返回文件路径。"""
        rows = self.conn.execute("SELECT * FROM experiments ORDER BY created_at").fetchall()
        headers = [
            "experiment_id", "parent_id", "type", "status", "commit", "seed",
            "L2", "PVB", "EPE", "runtime_ms", "peak_memory_gb", "decision", "reason", "created_at",
        ]
        with self.results_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers, delimiter="\t")
            writer.writeheader()
            for r in rows:
                rid = r["experiment_id"]
                m = self.get_metrics(rid)
                ru = self.conn.execute(
                    "SELECT * FROM resource_usage WHERE experiment_id=?", (rid,)
                ).fetchone()
                dec = self.decision_history(rid)
                last = dec[-1] if dec else {}
                writer.writerow(
                    {
                        "experiment_id": rid,
                        "parent_id": r["parent_id"] or "",
                        "type": r["type"],
                        "status": r["status"],
                        "commit": r["commit"] or "",
                        "seed": r["seed"] if r["seed"] is not None else "",
                        "L2": m.get("L2", ""),
                        "PVB": m.get("PVB", ""),
                        "EPE": m.get("EPE", ""),
                        "runtime_ms": m.get("runtime_ms", ""),
                        "peak_memory_gb": (ru["peak_memory_gb"] if ru else ""),
                        "decision": last.get("decision", ""),
                        "reason": last.get("reason", ""),
                        "created_at": r["created_at"] or "",
                    }
                )
        return str(self.results_path)
