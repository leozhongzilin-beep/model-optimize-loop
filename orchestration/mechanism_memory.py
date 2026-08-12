"""M7: mechanism_memory — Structured mechanism knowledge management.

Manages causal mechanism hypotheses with:
  - hypothesis_id lineage tracking
  - confidence updates based on supporting/falsifying evidence
  - diagnostic signature matching (numeric fingerprint, not just text overlap)
  - four memory types: Result / Mechanism / Failure / Diagnostic Procedure

Mechanism status lifecycle:
  HYPOTHESIS → (evidence accumulates) → SUPPORTED → (multi-seed/controlled ablation) → CONFIRMED
  HYPOTHESIS → (contrary evidence) → FALSIFIED
  Any → (insufficient evidence) → INCONCLUSIVE
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


# --------------------------------------------------------------------------- #
# Memory types
# --------------------------------------------------------------------------- #

MEMORY_TYPES = ["result", "mechanism", "failure", "diagnostic_procedure"]


# --------------------------------------------------------------------------- #
# Mechanism Store
# --------------------------------------------------------------------------- #


class MechanismStore:
    """Persistent store for mechanism knowledge.

    Stored as JSONL at memory/mechanisms.jsonl (one line per mechanism).
    """

    def __init__(self, framework_root: str | Path):
        self.root = Path(framework_root)
        self.path = self.root / "memory" / "mechanisms.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []
        records = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records

    def _append(self, record: dict) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ #
    # CRUD
    # ------------------------------------------------------------------ #

    def record_mechanism(
        self,
        *,
        hypothesis_id: str,
        claim: str,
        memory_type: str = "mechanism",
        evidence_for: list[str] | None = None,
        evidence_against: list[str] | None = None,
        competing_explanations: list[str] | None = None,
        confidence: float = 0.3,
        status: str = "HYPOTHESIS",
        affected_stage: str | None = None,
        affected_patterns: list[str] | None = None,
        diagnostic_signature: dict[str, Any] | None = None,
        supporting_experiments: list[str] | None = None,
        falsifying_experiments: list[str] | None = None,
        experiment_id: str | None = None,
        symptom: str | None = None,
        falsification_condition: str = "",
    ) -> dict:
        """Record a new mechanism hypothesis."""
        existing = self._load()
        seq = sum(1 for r in existing if r.get("hypothesis_id") == hypothesis_id) + 1

        record = {
            "mechanism_id": f"{hypothesis_id}#{seq}",
            "hypothesis_id": hypothesis_id,
            "claim": claim,
            "memory_type": memory_type,
            "evidence_for": evidence_for or [],
            "evidence_against": evidence_against or [],
            "competing_explanations": competing_explanations or [],
            "confidence": confidence,
            "status": status,
            "affected_stage": affected_stage,
            "affected_patterns": affected_patterns or [],
            "diagnostic_signature": diagnostic_signature or {},
            "supporting_experiments": supporting_experiments or [],
            "falsifying_experiments": falsifying_experiments or [],
            "experiment_id": experiment_id,
            "symptom": symptom,
            "falsification_condition": falsification_condition,
        }
        self._append(record)
        return record

    def update_confidence(
        self,
        hypothesis_id: str,
        new_evidence: str,
        is_supporting: bool,
        experiment_id: str,
        confidence_delta: float = 0.1,
    ) -> dict | None:
        """Update a mechanism's confidence based on new evidence.

        Returns updated record, or None if hypothesis_id not found.
        """
        records = self._load()
        updated = None
        for r in records:
            if r.get("hypothesis_id") == hypothesis_id and r.get("status") != "FALSIFIED":
                if is_supporting:
                    r["evidence_for"].append(new_evidence)
                    r["supporting_experiments"].append(experiment_id)
                    r["confidence"] = min(0.95, r["confidence"] + confidence_delta)
                    if r["confidence"] >= 0.6:
                        r["status"] = "SUPPORTED"
                    if r["confidence"] >= 0.8 and len(r["supporting_experiments"]) >= 2:
                        r["status"] = "CONFIRMED"
                else:
                    r["evidence_against"].append(new_evidence)
                    r["falsifying_experiments"].append(experiment_id)
                    r["confidence"] = max(0.0, r["confidence"] - confidence_delta)
                    if r["confidence"] < 0.2:
                        r["status"] = "FALSIFIED"
                updated = r
                break

        if updated:
            # Rewrite file
            with self.path.open("w", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")

        return updated

    def get_lineage(self, hypothesis_id: str) -> list[dict]:
        """Get all versions of a hypothesis (full lineage)."""
        records = self._load()
        return [r for r in records if r.get("hypothesis_id") == hypothesis_id]

    def query_mechanisms(
        self,
        *,
        diagnostic_signature: dict[str, Any] | None = None,
        affected_stage: str | None = None,
        status: str | None = None,
        memory_type: str | None = None,
        top_k: int = 5,
    ) -> list[dict]:
        """Query mechanisms by structured signature, stage, or status.

        Uses numeric fingerprint matching when diagnostic_signature is provided:
        compares overlapping keys numerically, not just text overlap.
        """
        records = self._load()

        # Filter by metadata
        if affected_stage:
            records = [r for r in records if r.get("affected_stage") == affected_stage]
        if status:
            records = [r for r in records if r.get("status") == status]
        if memory_type:
            records = [r for r in records if r.get("memory_type") == memory_type]

        # Score by diagnostic signature similarity (numeric)
        if diagnostic_signature:
            def signature_score(r: dict) -> float:
                sig = r.get("diagnostic_signature", {})
                if not sig or not diagnostic_signature:
                    return 0.0
                common_keys = set(sig.keys()) & set(diagnostic_signature.keys())
                if not common_keys:
                    return 0.0
                scores = []
                for k in common_keys:
                    try:
                        v1, v2 = float(sig[k]), float(diagnostic_signature[k])
                        if abs(v2) < 1e-9:
                            scores.append(1.0 if abs(v1) < 1e-9 else 0.0)
                        else:
                            ratio = min(abs(v1), abs(v2)) / max(abs(v1), abs(v2))
                            scores.append(ratio)
                    except (ValueError, TypeError):
                        pass
                return sum(scores) / len(scores) if scores else 0.0

            records.sort(key=signature_score, reverse=True)
        else:
            # Sort by confidence descending
            records.sort(key=lambda r: r.get("confidence", 0), reverse=True)

        return records[:top_k]

    def list_active_hypotheses(self) -> list[dict]:
        """List all non-falsified hypotheses."""
        records = self._load()
        return [r for r in records if r.get("status") != "FALSIFIED"]


# --------------------------------------------------------------------------- #
# Convenience functions
# --------------------------------------------------------------------------- #


def record_mechanism_from_experiment(
    store: MechanismStore,
    *,
    experiment_id: str,
    claim: str,
    evidence_for: list[str],
    evidence_against: list[str] | None = None,
    competing: list[str] | None = None,
    confidence: float = 0.3,
    affected_stage: str | None = None,
    symptom: str | None = None,
    falsification: str = "",
) -> dict:
    """Record a mechanism hypothesis from an experiment."""
    hypo_id = f"HYP-{experiment_id}"
    return store.record_mechanism(
        hypothesis_id=hypo_id,
        claim=claim,
        evidence_for=evidence_for,
        evidence_against=evidence_against or [],
        competing_explanations=competing or [],
        confidence=confidence,
        status="HYPOTHESIS",
        affected_stage=affected_stage,
        experiment_id=experiment_id,
        symptom=symptom,
        falsification_condition=falsification,
    )


__all__ = [
    "MechanismStore",
    "record_mechanism_from_experiment",
    "MEMORY_TYPES",
]
