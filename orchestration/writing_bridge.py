"""Autonomous writing-request consumer for project experiments.

The writing agent submits a strict request and returns.  This module validates
the request through model-optimize-loop, launches a detached worker, reuses
compatible historical runs, executes only missing seeds, registers the new
evidence, appends an ExperimentResponse, and resumes the writing pipeline.

The deterministic adapter supports configuration/seed sweeps through a
project profile.  The historical LPD-ILT/LithoBench layout remains the default
when no profile is supplied, so existing commands and saved jobs keep working.
Requests that would require inventing a new metric or editing protected
training/evaluation code fail explicitly instead of silently running the wrong
experiment.
"""
from __future__ import annotations

import argparse
from collections import deque
import hashlib
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from orchestration.approval_gate import ApprovalGate, VERDICT_APPROVED
from orchestration.preflight import Preflight
from orchestration.registry import Registry
from orchestration.runner import Runner
from orchestration.schema import ExperimentPlan, ExperimentRecord, RunSpec


SCHEMA_VERSION = "1.0"
TERMINAL_JOB_STATES = {"COMPLETED", "RESUME_COMPLETED", "FAILED", "REJECTED"}
TERMINAL_RESPONSE_STATES = {"COMPLETED", "FAILED", "REJECTED", "CANCELLED"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def _write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _append_jsonl(path: Path, record: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        value = json.loads(line)
        if isinstance(value, dict):
            records.append(value)
    return records


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _run_streamed(command: list[str], cwd: Path, log_path: Path) -> tuple[int, str]:
    """Tee child output to disk and worker stdout so watchdog sees progress."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tail: deque[str] = deque(maxlen=120)
    child_env = os.environ.copy()
    # Windows commonly defaults redirected Python streams to the active ANSI
    # code page (for example GBK).  The bridge consumes the pipe as UTF-8, so
    # make that contract explicit for every Python experiment subprocess.
    child_env["PYTHONIOENCODING"] = "utf-8"
    child_env["PYTHONUTF8"] = "1"
    with log_path.open("w", encoding="utf-8", errors="replace") as log_handle:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
        )
        assert process.stdout is not None
        for line in process.stdout:
            log_handle.write(line)
            log_handle.flush()
            _write_stream_safely(sys.stdout, line)
            sys.stdout.flush()
            tail.append(line)
        return_code = process.wait()
    return return_code, "".join(tail)


def _write_stream_safely(stream: Any, text: str) -> None:
    """Write text without letting a narrow Windows code page kill the worker."""
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "utf-8"
        safe_text = text.encode(encoding, errors="backslashreplace").decode(encoding)
        stream.write(safe_text)


def _request_text(request: Mapping[str, Any]) -> str:
    return "\n".join(
        str(request.get(key, ""))
        for key in (
            "experiment", "protocol_summary", "question", "hypothesis",
            "success_metric", "success_condition", "budget", "budget_description",
        )
    )


def _extract_seeds(text: str) -> list[int]:
    seeds: set[int] = set()
    for match in re.finditer(r"(\d{3,10})\s*[-\u2013\u2014]\s*(\d{3,10})", text):
        context = text[max(0, match.start() - 32):match.end() + 8].lower()
        if "seed" not in context:
            continue
        start, end = int(match.group(1)), int(match.group(2))
        if 0 <= end - start <= 32:
            seeds.update(range(start, end + 1))
    for match in re.finditer(r"seeds?\s*(?:=|:|\{|\[|\()?\s*([0-9, /]+)", text, re.IGNORECASE):
        seeds.update(int(item) for item in re.findall(r"\d{3,10}", match.group(1)))
    return sorted(seeds)


def normalize_request(request: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(request)
    if not data.get("request_id"):
        raise ValueError("Writing request has no request_id")
    if data.get("experiment") and not data.get("protocol_summary"):
        data["protocol_summary"] = data["experiment"]
    if data.get("success_metric") and not data.get("success_condition"):
        data["success_condition"] = data["success_metric"]
    text = _request_text(data)
    if not data.get("seeds"):
        data["seeds"] = _extract_seeds(text)
    data["seeds"] = sorted({int(seed) for seed in data.get("seeds", [])})
    if not data["seeds"]:
        raise ValueError(
            "Automatic execution needs an explicit seed list/range; the request did not provide one"
        )
    if not data.get("required_metrics"):
        lowered = text.lower()
        aliases = (
            ("score", "normalized_score"), ("l2", "official_l2"),
            ("pvb", "official_pvb"), ("epe", "official_epe"),
            ("runtime", "runtime_seconds"),
        )
        data["required_metrics"] = [canonical for token, canonical in aliases if token in lowered]
    if not data.get("required_metrics"):
        data["required_metrics"] = ["normalized_score", "official_l2", "official_pvb", "official_epe"]
    data.setdefault("type", "CONFIRMATION_RUN")
    data.setdefault("variables", {})
    data.setdefault("controlled_variables", [])
    data.setdefault("requested_artifacts", ["result.json"])
    data.setdefault("priority", "MEDIUM")
    data.setdefault("budget_name", "promotion")
    return data


def _get_dot(data: Mapping[str, Any], dotted: str) -> Any:
    value: Any = data
    for part in dotted.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return None
        value = value[part]
    return value


def _resolved_inside(root: Path, value: str, *, field: str) -> Path:
    """Resolve a profile path and reject accidental workspace escapes."""
    candidate = Path(value)
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Project profile field {field!r} escapes workspace_root: {value}") from exc
    return resolved


@dataclass(frozen=True)
class BridgeProjectProfile:
    """Frozen project contract used by the writing/experiment bridge."""

    schema_version: str
    project_id: str
    goal_id: str
    adapter: str
    workspace_root: Path
    runner_module: str
    search_space: str
    protocol: str
    results_root: str
    result_file: str
    config_file: str
    bundle_exporter: str

    @classmethod
    def legacy(cls, workspace_root: Path) -> "BridgeProjectProfile":
        """Return the pre-profile LPD-ILT layout for backwards compatibility."""
        return cls(
            schema_version=SCHEMA_VERSION,
            project_id="lpd-ilt",
            goal_id="GOAL-ILT-001",
            adapter="lithobench_seed_sweep",
            workspace_root=workspace_root.resolve(),
            runner_module="pw_lpd_ilt.run_experiment",
            search_space="pw_lpd_ilt/configs/search_space_seedavg.json",
            protocol="pw_lpd_ilt/configs/fixed_protocol.json",
            results_root="runs/agent_experiments",
            result_file="result.json",
            config_file="generated_config.json",
            bundle_exporter="lithobench_results",
        )

    @classmethod
    def load(
        cls,
        profile_path: Path,
        workspace_root: Path | None = None,
    ) -> "BridgeProjectProfile":
        profile_path = profile_path.resolve()
        if not profile_path.exists():
            raise ValueError(f"Project profile does not exist: {profile_path}")
        if profile_path.suffix.lower() == ".json":
            raw = json.loads(profile_path.read_text(encoding="utf-8-sig"))
        else:
            raw = yaml.safe_load(profile_path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, Mapping):
            raise ValueError(f"Project profile must contain an object: {profile_path}")
        return cls.from_mapping(raw, workspace_root=workspace_root)

    @classmethod
    def from_mapping(
        cls,
        raw: Mapping[str, Any],
        workspace_root: Path | None = None,
    ) -> "BridgeProjectProfile":
        runner = raw.get("runner") or {}
        experiment = raw.get("experiment") or {}
        results = raw.get("results") or {}
        bundle = raw.get("bundle") or {}
        if not all(isinstance(item, Mapping) for item in (runner, experiment, results, bundle)):
            raise ValueError("Project profile runner/experiment/results/bundle fields must be objects")

        configured_root = raw.get("workspace_root")
        root_value = workspace_root if workspace_root is not None else configured_root
        if not root_value:
            raise ValueError(
                "Project workspace is missing; pass --workspace-root or set workspace_root in the profile"
            )
        root = Path(str(root_value)).resolve()
        project_id = str(raw.get("project_id") or "").strip()
        if not project_id:
            raise ValueError("Project profile is missing project_id")
        adapter = str(raw.get("adapter") or "config_seed_sweep").strip()
        if adapter not in {"config_seed_sweep", "lithobench_seed_sweep"}:
            raise ValueError(f"Unsupported project adapter: {adapter}")
        runner_module = str(runner.get("module") or raw.get("runner_module") or "").strip()
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", runner_module):
            raise ValueError(f"Invalid runner module in project profile: {runner_module!r}")

        search_space = str(experiment.get("search_space") or raw.get("search_space") or "").strip()
        protocol = str(experiment.get("fixed_protocol") or experiment.get("protocol") or raw.get("protocol") or "").strip()
        results_root = str(results.get("root") or raw.get("results_root") or "runs/agent_experiments").strip()
        if not search_space or not protocol:
            raise ValueError("Project profile must define experiment.search_space and experiment.fixed_protocol")
        result_file = str(results.get("result_file") or raw.get("result_file") or "result.json").strip()
        config_file = str(results.get("config_file") or raw.get("config_file") or "generated_config.json").strip()
        for field, value in (("result_file", result_file), ("config_file", config_file)):
            if Path(value).name != value or value in {"", ".", ".."}:
                raise ValueError(f"Project profile {field} must be a filename, got {value!r}")
        bundle_exporter = str(bundle.get("exporter") or raw.get("bundle_exporter") or "registry").strip()
        if bundle_exporter not in {"registry", "lithobench_results"}:
            raise ValueError(f"Unsupported bundle exporter: {bundle_exporter}")

        profile = cls(
            schema_version=str(raw.get("schema_version") or SCHEMA_VERSION),
            project_id=project_id,
            goal_id=str(raw.get("goal_id") or f"GOAL-{project_id.upper()}").strip(),
            adapter=adapter,
            workspace_root=root,
            runner_module=runner_module,
            search_space=search_space,
            protocol=protocol,
            results_root=results_root,
            result_file=result_file,
            config_file=config_file,
            bundle_exporter=bundle_exporter,
        )
        # Validate all profile-controlled paths early, before preflight or a worker launch.
        for field, value in (
            ("experiment.search_space", profile.search_space),
            ("experiment.fixed_protocol", profile.protocol),
            ("results.root", profile.results_root),
        ):
            _resolved_inside(root, value, field=field)
        return profile

    def resolve_path(self, value: str, *, field: str) -> Path:
        return _resolved_inside(self.workspace_root, value, field=field)

    def to_mapping(self) -> dict[str, Any]:
        """Serialize the resolved contract into a job so reruns are reproducible."""
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "goal_id": self.goal_id,
            "adapter": self.adapter,
            "workspace_root": str(self.workspace_root),
            "runner": {"module": self.runner_module},
            "experiment": {
                "search_space": self.search_space,
                "fixed_protocol": self.protocol,
            },
            "results": {
                "root": self.results_root,
                "result_file": self.result_file,
                "config_file": self.config_file,
            },
            "bundle": {"exporter": self.bundle_exporter},
        }


@dataclass(frozen=True)
class RunEvidence:
    experiment_id: str
    parent_experiment_id: str | None
    result_path: Path
    result: dict[str, Any]
    config: dict[str, Any]
    seed: int
    score: float
    signature: str
    created_at: str


class ConfigSeedSweepRequestAdapter:
    """Resolve a request to a historical configuration plus missing seeds."""

    def __init__(
        self,
        workspace_root: Path,
        job_dir: Path,
        profile: BridgeProjectProfile,
    ):
        self.root = workspace_root.resolve()
        self.job_dir = job_dir.resolve()
        self.profile = profile
        if self.root != profile.workspace_root:
            raise ValueError(
                f"Adapter workspace {self.root} differs from profile workspace {profile.workspace_root}"
            )
        self.runs_root = profile.resolve_path(profile.results_root, field="results.root")
        self.search_space = profile.resolve_path(
            profile.search_space, field="experiment.search_space"
        )
        self.protocol = profile.resolve_path(
            profile.protocol, field="experiment.fixed_protocol"
        )
        if not self.search_space.exists():
            raise ValueError(f"Seed-aware search space is missing: {self.search_space}")
        if not self.protocol.exists():
            raise ValueError(f"Fixed protocol is missing: {self.protocol}")
        search = _load_json(self.search_space)
        self.signature_paths = sorted({
            str(item["config_path"])
            for item in search.get("search_parameters", [])
            if item.get("config_path") and item.get("config_path") != "train.seed"
        })

    def _signature(self, config: Mapping[str, Any]) -> str:
        payload = {path: _get_dot(config, path) for path in self.signature_paths}
        # Budget is not a search parameter but changes the scientific protocol.
        payload["train.epochs"] = _get_dot(config, "train.epochs")
        payload["data.train_limit"] = _get_dot(config, "data.train_limit")
        payload["data.val_limit"] = _get_dot(config, "data.val_limit")
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def scan_runs(self) -> list[RunEvidence]:
        records: list[RunEvidence] = []
        for result_path in sorted(self.runs_root.glob(f"*/{self.profile.result_file}")):
            try:
                result = _load_json(result_path)
                if result.get("status") != "completed":
                    continue
                score = float((result.get("objective") or {})["normalized_score"])
                config_path = result_path.parent / self.profile.config_file
                config = _load_json(config_path)
                seed = int(_get_dot(config, "train.seed"))
            except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
                continue
            records.append(RunEvidence(
                experiment_id=str(result.get("experiment_id") or result_path.parent.name),
                parent_experiment_id=(
                    str(result["parent_experiment_id"])
                    if result.get("parent_experiment_id")
                    else None
                ),
                result_path=result_path.resolve(),
                result=result,
                config=config,
                seed=seed,
                score=score,
                signature=self._signature(config),
                created_at=str(result.get("created_at_utc") or ""),
            ))
        if not records:
            raise ValueError(
                f"No completed scored runs for project {self.profile.project_id!r} "
                f"found under {self.runs_root}"
            )
        return records

    @staticmethod
    def _desired_hidden_channels(request: Mapping[str, Any]) -> int | None:
        variables = request.get("variables") or {}
        for key in ("model.hidden_channels", "hidden_channels"):
            if key in variables:
                return int(variables[key])
        text = _request_text(request)
        direct = re.search(
            r"(?:run|rerun|evaluate|test)\b[^.\n]{0,100}?\bhc\s*(\d+)",
            text,
            flags=re.IGNORECASE,
        )
        if direct:
            return int(direct.group(1))
        first = re.search(r"\bhc\s*(\d+)", text, flags=re.IGNORECASE)
        return int(first.group(1)) if first else None

    @staticmethod
    def _claimed_score(request: Mapping[str, Any], hidden: int | None) -> float | None:
        if hidden is None:
            return None
        text = _request_text(request)
        match = re.search(
            rf"hc\s*{hidden}\b[^\n]{{0,160}}?\b(0\.\d+)\b",
            text,
            flags=re.IGNORECASE,
        )
        return float(match.group(1)) if match else None

    @staticmethod
    def _explicit_run(request: Mapping[str, Any], records: Iterable[RunEvidence]) -> str | None:
        ids = {record.experiment_id for record in records}
        configured = request.get("baseline_run_id") or (request.get("execution") or {}).get("source_experiment_id")
        if configured and str(configured) in ids:
            return str(configured)
        text = _request_text(request)
        for experiment_id in sorted(ids, key=len, reverse=True):
            if experiment_id in text:
                return experiment_id
        return None

    def resolve(self, request: Mapping[str, Any]) -> dict[str, Any]:
        request = normalize_request(request)
        records = self.scan_runs()
        by_signature: dict[str, list[RunEvidence]] = {}
        for record in records:
            by_signature.setdefault(record.signature, []).append(record)

        explicit = self._explicit_run(request, records)
        hidden = self._desired_hidden_channels(request)
        claimed_score = self._claimed_score(request, hidden)
        groups: list[list[RunEvidence]] = []
        for group in by_signature.values():
            if explicit and not any(item.experiment_id == explicit for item in group):
                continue
            if hidden is not None and int(_get_dot(group[0].config, "model.hidden_channels")) != hidden:
                continue
            groups.append(group)
        if not groups:
            raise ValueError(
                "No historical configuration matches the request. Supply baseline_run_id or "
                "a concrete config variable such as model.hidden_channels."
            )

        def unique_seed_records(group: list[RunEvidence]) -> dict[int, RunEvidence]:
            selected: dict[int, RunEvidence] = {}
            for item in sorted(group, key=lambda row: (row.created_at, row.experiment_id)):
                selected.setdefault(item.seed, item)
            return selected

        def group_key(group: list[RunEvidence]) -> tuple[int, float, str]:
            unique = unique_seed_records(group)
            mean = statistics.mean(item.score for item in unique.values())
            distance = abs(mean - claimed_score) if claimed_score is not None else 0.0
            # A request for a seed-averaged baseline should prefer the family
            # that already has the strongest cross-seed provenance.  The
            # claimed score then disambiguates among equally supported groups;
            # this avoids mistaking an unrelated one-off run whose score merely
            # rounds to the same value for the requested baseline.
            return (-len(unique), distance, group[0].experiment_id)

        selected_group = min(groups, key=group_key)
        # Bridge-generated runs materialize some implicit config defaults (for
        # example ``None`` becomes ``0.0`` or ``"none"``), which can change the
        # serialized signature without changing the experiment.  Direct parent
        # provenance is stronger evidence here: include completed WRITE_* runs
        # derived from the selected baseline, while avoiding unrelated children.
        selected_ids = {item.experiment_id for item in selected_group}
        bridge_descendants = [
            item
            for item in records
            if item.experiment_id.startswith("WRITE_")
            and item.parent_experiment_id in selected_ids
        ]
        existing = unique_seed_records([*selected_group, *bridge_descendants])
        representative = existing.get(request["seeds"][0]) or min(
            existing.values(), key=lambda item: (item.created_at, item.experiment_id)
        )
        changes = dict(representative.result.get("normalized_changes") or {})
        changes.pop("train.seed", None)
        for key, value in (request.get("variables") or {}).items():
            if key in {"source_experiment_id", "baseline_run_id"}:
                continue
            changes[str(key)] = value

        specs_dir = self.job_dir / "specs"
        specs_dir.mkdir(parents=True, exist_ok=True)
        resolved_runs: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        suffix = re.sub(r"[^A-Za-z0-9_-]", "_", str(request["request_id"]))[-20:]
        for seed in request["seeds"]:
            if seed in existing:
                item = existing[seed]
                resolved_runs.append({
                    "seed": seed,
                    "experiment_id": item.experiment_id,
                    "result_path": str(item.result_path),
                    "reused": True,
                })
                continue
            experiment_id = f"WRITE_{suffix}_seed{seed}"
            spec_path = specs_dir / f"{experiment_id}.json"
            spec_changes = dict(changes)
            spec_changes["train.seed"] = seed
            spec = {
                "experiment_id": experiment_id,
                "parent_experiment_id": representative.experiment_id,
                "hypothesis": (
                    f"Writing request {request['request_id']} seed={seed}: "
                    f"{request.get('hypothesis') or request.get('question')}"
                ),
                "changes": spec_changes,
                "budget": str(request.get("budget_name") or representative.result.get("budget") or "promotion"),
            }
            _write_json_atomic(spec_path, spec)
            item = {
                "seed": seed,
                "experiment_id": experiment_id,
                "spec_path": str(spec_path),
                "result_path": str(
                    self.runs_root / experiment_id / self.profile.result_file
                ),
                "reused": False,
            }
            resolved_runs.append(item)
            missing.append(item)
        return {
            "adapter": self.profile.adapter,
            "project_id": self.profile.project_id,
            "runner_module": self.profile.runner_module,
            "source_experiment_id": representative.experiment_id,
            "source_signature": representative.signature,
            "desired_hidden_channels": hidden,
            "claimed_score": claimed_score,
            "search_space": str(self.search_space),
            "protocol": str(self.protocol),
            "runs": resolved_runs,
            "missing_runs": missing,
        }


class LithoBenchRequestAdapter(ConfigSeedSweepRequestAdapter):
    """Backwards-compatible constructor for the historical LPD-ILT layout."""

    def __init__(self, lithobench_root: Path, job_dir: Path):
        super().__init__(
            lithobench_root,
            job_dir,
            BridgeProjectProfile.legacy(lithobench_root),
        )


def _build_runner_command(
    profile: BridgeProjectProfile,
    experiment_python: Path,
    execution: Mapping[str, Any],
    item: Mapping[str, Any],
) -> list[str]:
    return [
        str(experiment_python),
        "-m",
        profile.runner_module,
        "--spec",
        str(item["spec_path"]),
        "--search-space",
        str(execution["search_space"]),
        "--protocol",
        str(execution["protocol"]),
    ]


def _flat_metrics(result: Mapping[str, Any]) -> dict[str, float]:
    official = (result.get("official_evaluation") or {}).get("mean") or {}
    objective = result.get("objective") or {}
    mapping = {
        "normalized_score": objective.get("normalized_score"),
        "official_l2": official.get("l2"),
        "official_pvb": official.get("pvb"),
        "official_epe": official.get("epe"),
        "runtime_seconds": official.get("runtime_seconds"),
    }
    return {
        key: float(value) for key, value in mapping.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    }


def _aggregate_results(run_entries: Iterable[Mapping[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    per_seed: list[dict[str, Any]] = []
    metric_values: dict[str, list[float]] = {}
    for entry in run_entries:
        result_path = Path(str(entry["result_path"]))
        result = _load_json(result_path)
        metrics = _flat_metrics(result)
        per_seed.append({
            "seed": int(entry["seed"]),
            "experiment_id": str(result.get("experiment_id") or entry["experiment_id"]),
            "reused": bool(entry.get("reused")),
            "metrics": metrics,
            "result_path": str(result_path.resolve()),
        })
        for name, value in metrics.items():
            metric_values.setdefault(name, []).append(value)
    aggregate: dict[str, Any] = {
        "seed_count": len(per_seed),
        "seeds": [item["seed"] for item in per_seed],
        "metrics": {},
    }
    for name, values in metric_values.items():
        aggregate["metrics"][name] = {
            "mean": statistics.mean(values),
            "std": statistics.stdev(values) if len(values) > 1 else 0.0,
            "min": min(values),
            "max": max(values),
            "n": len(values),
        }
    return aggregate, per_seed


def _comparison(request: Mapping[str, Any], aggregate: Mapping[str, Any]) -> dict[str, Any]:
    text = _request_text(request)
    matches = re.findall(
        r"hc\s*(\d+)[^\n]{0,120}?(?:mean|均值)[^0-9]{0,20}(0\.\d+)",
        text,
        flags=re.IGNORECASE,
    )
    score_mean = ((aggregate.get("metrics") or {}).get("normalized_score") or {}).get("mean")
    if not matches or not isinstance(score_mean, (int, float)):
        return {}
    reference_name, reference_score_text = matches[-1]
    reference_score = float(reference_score_text)
    improvement = float(score_mean) - reference_score
    threshold_match = re.search(r">\s*(0\.\d+)\s*difference", text, flags=re.IGNORECASE)
    threshold = float(threshold_match.group(1)) if threshold_match else 0.0
    return {
        "reference": f"hc{reference_name}",
        "reference_normalized_score_mean": reference_score,
        "target_normalized_score_mean": float(score_mean),
        "reference_improvement_lower_is_better": improvement,
        "threshold": threshold,
        "claim_supported": improvement > threshold,
    }


def _register_result(
    registry: Registry,
    result_path: Path,
    *,
    goal_id: str,
    request_type: str,
    constitution_version: str | None,
) -> None:
    result = _load_json(result_path)
    experiment_id = str(result["experiment_id"])
    metrics = _flat_metrics(result)
    artifacts = result.get("artifacts") or {}
    registry.insert_experiment(ExperimentRecord(
        experiment_id=experiment_id,
        parent_id=result.get("parent_experiment_id"),
        goal_id=goal_id,
        type=request_type,
        status="COMPLETED",
        hypothesis=result.get("hypothesis"),
        workspace=str(result_path.parent),
        config=result.get("normalized_changes") or {},
        seed=(result.get("normalized_changes") or {}).get("train.seed"),
        single_seed=True,
        artifacts=[],
        constitution_version=constitution_version,
        created_at=result.get("created_at_utc"),
        completed_at=_now(),
    ))
    registry.insert_metrics(experiment_id, metrics)
    for name, value in artifacts.items():
        if not isinstance(value, str) or not value:
            continue
        path = Path(value)
        if not path.exists() or not path.is_file():
            continue
        registry.insert_artifact(
            experiment_id,
            artifact_id=f"{experiment_id}:{name}",
            artifact_type=str(name),
            uri=str(path.resolve()),
            sha256=_sha256(path),
            size=path.stat().st_size,
        )
    registry.insert_decision(
        experiment_id,
        "EVIDENCE_COLLECTED",
        "Run completed for an autonomous writing-agent evidence request",
        evidence=[f"{name}={value}" for name, value in metrics.items()],
        hypothesis_outcome="CONFIRMED" if (result.get("objective") or {}).get("passed") else "INCONCLUSIVE",
        decided_by="writing_bridge",
    )
    registry.insert_resource_usage(
        experiment_id,
        gpu_hours=float(result.get("duration_seconds") or 0.0) / 3600.0,
        runtime_s=float(result.get("duration_seconds") or 0.0),
    )


def _append_response_once(paper_dir: Path, response: Mapping[str, Any]) -> None:
    path = paper_dir / "EXPERIMENT_RESPONSES.jsonl"
    request_id = str(response["request_id"])
    existing = [
        item for item in _read_jsonl(path)
        if str(item.get("request_id")) == request_id
        and str(item.get("status")) == str(response.get("status"))
    ]
    if not existing:
        _append_jsonl(path, response)


def _update_state(job: Mapping[str, Any], status: str, **updates: Any) -> dict[str, Any]:
    state_path = Path(str(job["state_path"]))
    current = _load_json(state_path) if state_path.exists() else {}
    current.update(updates)
    current.update({"job_id": job["job_id"], "request_id": job["request"]["request_id"], "status": status, "updated_at": _now()})
    _write_json_atomic(state_path, current)
    return current


def _clear_own_watchdog_state(loop_root: Path, bridge_experiment_id: str) -> None:
    restart_path = loop_root / "state" / "restart_spec.json"
    try:
        restart = _load_json(restart_path)
    except (OSError, ValueError, json.JSONDecodeError):
        return
    current_id = str((restart.get("run_spec") or {}).get("experiment_id", ""))
    if current_id != bridge_experiment_id:
        return
    for name in ("restart_spec.json", "watchdog_state.json"):
        try:
            (loop_root / "state" / name).unlink()
        except FileNotFoundError:
            pass


def run_job(job_path: Path, *, execute_missing: bool = True, resume: bool | None = None) -> dict[str, Any]:
    job = _load_json(job_path.resolve())
    loop_root = Path(str(job["loop_root"])).resolve()
    paper_dir = Path(str(job["paper_dir"])).resolve()
    workspace_value = job.get("workspace_root") or job.get("lithobench_root")
    if not workspace_value:
        raise ValueError("Bridge job has no workspace_root")
    workspace_root = Path(str(workspace_value)).resolve()
    raw_profile = job.get("project")
    profile = (
        BridgeProjectProfile.from_mapping(raw_profile, workspace_root=workspace_root)
        if isinstance(raw_profile, Mapping)
        else BridgeProjectProfile.legacy(workspace_root)
    )
    experiment_python = Path(str(job["experiment_python"])).resolve()
    request = normalize_request(job["request"])
    bridge_experiment_id = str(job["bridge_experiment_id"])
    _update_state(job, "RUNNING", pid=None)
    print(f"[writing-bridge] accepted {request['request_id']}", flush=True)
    started = time.time()
    try:
        adapter = ConfigSeedSweepRequestAdapter(workspace_root, job_path.parent, profile)
        execution = adapter.resolve(request)
        print(
            f"[writing-bridge] source={execution['source_experiment_id']} "
            f"reuse={len(execution['runs']) - len(execution['missing_runs'])} "
            f"missing={len(execution['missing_runs'])}",
            flush=True,
        )
        _write_json_atomic(job_path.parent / "execution_plan.json", execution)
        _update_state(
            job,
            "RUNNING",
            execution_plan=str(job_path.parent / "execution_plan.json"),
            current_phase="executing_missing_runs",
        )
        if execution["missing_runs"] and not execute_missing:
            return _update_state(
                job,
                "DRY_RUN_READY",
                missing_runs=execution["missing_runs"],
                reused_runs=[item for item in execution["runs"] if item.get("reused")],
            )
        for index, item in enumerate(execution["missing_runs"], 1):
            result_path = Path(str(item["result_path"]))
            if result_path.exists():
                continue
            _update_state(
                job,
                "RUNNING",
                current_phase="training",
                current_experiment_id=item["experiment_id"],
                progress={"completed": index - 1, "total_missing": len(execution["missing_runs"])},
            )
            command = _build_runner_command(profile, experiment_python, execution, item)
            print(
                f"[writing-bridge] starting {item['experiment_id']} "
                f"({index}/{len(execution['missing_runs'])})",
                flush=True,
            )
            return_code, log_tail = _run_streamed(
                command,
                workspace_root,
                job_path.parent / f"{item['experiment_id']}.combined.log",
            )
            print(
                f"[writing-bridge] finished {item['experiment_id']} rc={return_code}",
                flush=True,
            )
            if return_code != 0 or not result_path.exists():
                raise RuntimeError(
                    f"Experiment {item['experiment_id']} failed with rc={return_code}: "
                    f"{log_tail[-2000:]}"
                )

        aggregate, per_seed = _aggregate_results(execution["runs"])
        comparison = _comparison(request, aggregate)
        registry = Registry(loop_root / "registry")
        manifest_path = Path(str(job.get("preflight_state_dir") or loop_root / "state")) / "constitution_manifest.json"
        manifest = _load_json(manifest_path) if manifest_path.exists() else {}
        raw_constitution_version = manifest.get("constitution_version")
        constitution_version = (
            str(raw_constitution_version) if raw_constitution_version is not None else None
        )
        for item in execution["runs"]:
            _register_result(
                registry,
                Path(str(item["result_path"])),
                goal_id=str(job["goal_id"]),
                request_type=str(request["type"]),
                constitution_version=constitution_version,
            )
        registry.conn.close()

        response = {
            "schema_version": SCHEMA_VERSION,
            "request_id": request["request_id"],
            "status": "COMPLETED",
            "created_at": _now(),
            "experiment_ids": [item["experiment_id"] for item in per_seed],
            "metrics": {
                name: summary["mean"]
                for name, summary in aggregate["metrics"].items()
            },
            "aggregate_results": aggregate,
            "per_seed_results": per_seed,
            "comparison": comparison,
            "decision": "EVIDENCE_COLLECTED",
            "hypothesis_outcome": (
                "CONFIRMED" if comparison.get("claim_supported") is True
                else "FALSIFIED" if comparison.get("claim_supported") is False
                else "INCONCLUSIVE"
            ),
            "artifacts": [
                {"type": "result_json", "uri": item["result_path"]}
                for item in per_seed
            ],
            "limitations": [],
            "provenance": {
                "adapter": execution["adapter"],
                "project_id": profile.project_id,
                "runner_module": profile.runner_module,
                "source_experiment_id": execution["source_experiment_id"],
                "loop_job": str(job_path.resolve()),
                "elapsed_seconds": round(time.time() - started, 3),
            },
        }
        _append_response_once(paper_dir, response)
        print(f"[writing-bridge] response recorded for {request['request_id']}", flush=True)
        _write_json_atomic(job_path.parent / "response.json", response)
        _update_state(job, "COMPLETED", current_phase="response_recorded", response=str(job_path.parent / "response.json"))

        should_resume = bool(job.get("auto_resume")) if resume is None else resume
        if should_resume:
            writing_python = Path(str(job["writing_python"])).resolve()
            writing_root = Path(str(job["writing_root"])).resolve()
            bundle = job.get("experiment_bundle")
            if bundle:
                if profile.bundle_exporter == "registry":
                    export_command = [
                        str(writing_python), "-m", "write_agent.orchestrator",
                        "export-bundle", "--loop-root", str(loop_root),
                        "--output", str(Path(str(bundle)).resolve()),
                    ]
                else:
                    export_command = [
                        str(writing_python), "-m", "write_agent.orchestrator",
                        "export-lithobench-bundle", "--lithobench-root", str(workspace_root),
                        "--output", str(Path(str(bundle)).resolve()),
                    ]
                exported = subprocess.run(
                    export_command, cwd=str(writing_root), capture_output=True, text=True,
                    encoding="utf-8", errors="replace", check=False,
                )
                if exported.returncode != 0:
                    raise RuntimeError(f"Evidence bundle refresh failed: {exported.stderr}")
            resume_command = [
                str(writing_python), "-m", "write_agent.cli", "--resume", str(paper_dir),
                "--auto-experiments", "--loop-root", str(loop_root),
                "--workspace-root", str(workspace_root),
                "--experiment-python", str(experiment_python),
            ]
            if job.get("project_profile"):
                resume_command += ["--project-profile", str(job["project_profile"])]
            writing_state_path = paper_dir / "WRITING_STATE.json"
            if writing_state_path.exists():
                writing_state = _load_json(writing_state_path)
                resume_options = writing_state.get("resume_options") or {}
                if resume_options.get("venue"):
                    resume_command += ["--venue", str(resume_options["venue"])]
                if resume_options.get("model"):
                    resume_command += ["--model", str(resume_options["model"])]
                if resume_options.get("max_rounds"):
                    resume_command += ["--max-rounds", str(resume_options["max_rounds"])]
            if bundle:
                resume_command += ["--experiment-bundle", str(Path(str(bundle)).resolve())]
            _update_state(job, "COMPLETED", current_phase="resuming_writer")
            print("[writing-bridge] resuming writing agent", flush=True)
            resumed = subprocess.run(
                resume_command,
                cwd=str(writing_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            (job_path.parent / "writer_resume.stdout.log").write_text(resumed.stdout, encoding="utf-8")
            (job_path.parent / "writer_resume.stderr.log").write_text(resumed.stderr, encoding="utf-8")
            if resumed.returncode != 0:
                raise RuntimeError(f"Writing resume failed: {resumed.stderr[-2000:]}")
            print("[writing-bridge] writing resume completed", flush=True)
            return _update_state(job, "RESUME_COMPLETED", current_phase="done")
        return _load_json(Path(str(job["state_path"])))
    except Exception as exc:
        response = {
            "schema_version": SCHEMA_VERSION,
            "request_id": request["request_id"],
            "status": "FAILED",
            "created_at": _now(),
            "experiment_ids": [],
            "metrics": {},
            "aggregate_results": {},
            "artifacts": [],
            "limitations": [str(exc)],
            "failure_reason": str(exc),
        }
        _append_response_once(paper_dir, response)
        _write_json_atomic(job_path.parent / "response.json", response)
        return _update_state(job, "FAILED", current_phase="failed", error=str(exc))
    finally:
        _clear_own_watchdog_state(loop_root, bridge_experiment_id)


def submit(args: argparse.Namespace) -> dict[str, Any]:
    loop_root = Path(__file__).resolve().parents[1]
    request = normalize_request(_load_json(Path(args.request_file).resolve()))
    paper_dir = Path(args.paper_dir).resolve()
    workspace_arg = getattr(args, "workspace_root", None) or getattr(args, "lithobench_root", None)
    project_profile_arg = getattr(args, "project_profile", None)
    project_profile_path = Path(project_profile_arg).resolve() if project_profile_arg else None
    if project_profile_path:
        profile = BridgeProjectProfile.load(
            project_profile_path,
            workspace_root=Path(workspace_arg) if workspace_arg else None,
        )
    else:
        if not workspace_arg:
            raise ValueError(
                "Project workspace is required; pass --workspace-root "
                "(--lithobench-root remains a legacy alias)"
            )
        profile = BridgeProjectProfile.legacy(Path(workspace_arg))
    workspace_root = profile.workspace_root
    if not workspace_root.exists() or not workspace_root.is_dir():
        raise ValueError(f"Project workspace does not exist: {workspace_root}")
    request_id = str(request["request_id"])
    request_safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", request_id)
    if project_profile_path:
        project_safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", profile.project_id)
        safe_id = f"{project_safe_id}--{request_safe_id}"
    else:
        safe_id = request_safe_id
    job_dir = loop_root / "state" / "writing_bridge" / "jobs" / safe_id
    job_path = job_dir / "job.json"
    state_path = job_dir / "state.json"
    bridge_identity = f"{profile.project_id}:{request_id}"
    bridge_experiment_id = (
        f"BRIDGE-{hashlib.sha256(bridge_identity.encode()).hexdigest()[:12].upper()}"
    )
    domain_identity = f"{profile.project_id}:{str(workspace_root).lower()}"
    domain_key = hashlib.sha256(domain_identity.encode("utf-8")).hexdigest()[:16]
    preflight_state_dir = loop_root / "state" / "preflight_domains" / domain_key
    if state_path.exists():
        state = _load_json(state_path)
        if state.get("status") in TERMINAL_JOB_STATES | {"DISPATCHED", "RUNNING", "DRY_RUN_READY"}:
            return {
                "job_id": safe_id,
                "request_id": request_id,
                "status": state.get("status"),
                "pid": state.get("pid"),
                "state_path": str(state_path),
                "idempotent": True,
            }

    goal_id = str(request.get("goal_id") or profile.goal_id)
    plan_data = {
        "experiment_id": bridge_experiment_id,
        "parent_run_id": request.get("baseline_run_id"),
        "goal_id": goal_id,
        "type": str(request.get("type", "CONFIRMATION_RUN")),
        "risk_level": str(request.get("risk_level", "L1")),
        "hypothesis": request.get("hypothesis") or request.get("question"),
        "changes": {
            "writing_request_id": request_id,
            "project_id": profile.project_id,
            "adapter": profile.adapter,
            "runner_module": profile.runner_module,
            "seed": request["seeds"][0],
            "seeds": request["seeds"],
            "variables": request.get("variables") or {},
            "output": str(job_dir),
        },
        "changed_files": [],
        "expected_metrics": {str(metric): "report exact value" for metric in request["required_metrics"]},
        "success_condition": str(request.get("success_condition") or "Return traceable requested evidence"),
        "failure_condition": str(request.get("failure_condition") or "Requested evidence cannot be produced"),
        "rollback_strategy": "No source changes; preserve failed run artifacts for diagnosis",
        "estimated_gpu_hours": float(request.get("estimated_gpu_hours") or 0.0),
        "approval_required": False,
        "workspace": str(workspace_root),
        "created_at": _now(),
    }
    plan = ExperimentPlan.model_validate(plan_data)
    approval = ApprovalGate(loop_root).check(plan, approval_mode="risk_based")
    if approval != VERDICT_APPROVED:
        _write_json_atomic(state_path, {
            "job_id": safe_id, "request_id": request_id, "status": "REJECTED",
            "reason": f"approval_gate={approval}", "updated_at": _now(),
        })
        raise ValueError(f"Experiment approval gate returned {approval}")
    preflight = Preflight(
        loop_root,
        domain_repo_root=workspace_root,
        state_dir=preflight_state_dir,
    ).run(
        plan,
        changed_files=[],
        config={"seed": request["seeds"][0], "output": str(job_dir)},
    )
    if not preflight["approved_to_run"]:
        _write_json_atomic(state_path, {
            "job_id": safe_id, "request_id": request_id, "status": "REJECTED",
            "reason": "preflight_failed", "preflight": dict(preflight), "updated_at": _now(),
        })
        raise ValueError(f"Preflight rejected the writing request: {dict(preflight)}")

    job = {
        "schema_version": SCHEMA_VERSION,
        "job_id": safe_id,
        "request": request,
        "goal_id": goal_id,
        "loop_root": str(loop_root),
        "paper_dir": str(paper_dir),
        "writing_root": str(Path(args.writing_root).resolve()),
        "project": profile.to_mapping(),
        "project_profile": str(project_profile_path) if project_profile_path else None,
        "workspace_root": str(workspace_root),
        # Kept in saved jobs so older worker builds can still consume LPD jobs.
        "lithobench_root": str(workspace_root),
        "experiment_python": str(Path(args.experiment_python).resolve()),
        "writing_python": str(Path(args.writing_python).resolve()),
        "experiment_bundle": str(Path(args.experiment_bundle).resolve()) if args.experiment_bundle else None,
        "auto_resume": bool(args.auto_resume),
        "bridge_experiment_id": bridge_experiment_id,
        "preflight_state_dir": str(preflight_state_dir),
        "state_path": str(state_path),
        "created_at": _now(),
        "preflight": dict(preflight),
    }
    _write_json_atomic(job_path, job)
    _write_json_atomic(job_dir / "experiment_plan.json", plan.model_dump(mode="json"))
    _write_json_atomic(state_path, {
        "job_id": safe_id,
        "request_id": request_id,
        "status": "DRY_RUN_READY" if args.dry_run else "DISPATCHED",
        "preflight": dict(preflight),
        "updated_at": _now(),
    })
    if args.dry_run:
        return {
            "job_id": safe_id, "request_id": request_id, "status": "DRY_RUN_READY",
            "pid": None, "state_path": str(state_path), "job_path": str(job_path),
        }

    run_spec = RunSpec(
        experiment_id=bridge_experiment_id,
        workspace=str(loop_root),
        entrypoint="orchestration/writing_bridge_worker.py",
        command_args=["--job", str(job_path)],
        resource_limits={"timeout_seconds": 7 * 24 * 3600, "max_gpu_memory_gb": 8},
        stdout_path=str(job_dir.relative_to(loop_root) / "worker.stdout.log"),
        stderr_path=str(job_dir.relative_to(loop_root) / "worker.stderr.log"),
    )
    registry = Registry(loop_root / "registry")
    pid = Runner(registry=registry, python_exe=sys.executable).launch_detached(
        run_spec,
        state_dir=str(loop_root / "state"),
        changed_files=[],
    )
    registry.conn.close()
    current = _load_json(state_path)
    if current.get("status") not in TERMINAL_JOB_STATES:
        current["pid"] = pid
        current["updated_at"] = _now()
        _write_json_atomic(state_path, current)
    return {
        "job_id": safe_id,
        "request_id": request_id,
        "status": current.get("status", "DISPATCHED"),
        "pid": pid,
        "state_path": str(state_path),
        "job_path": str(job_path),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Autonomous writing/experiment bridge")
    sub = parser.add_subparsers(dest="command", required=True)
    submit_parser = sub.add_parser("submit", help="Validate and launch a writing request")
    submit_parser.add_argument("--request-file", required=True)
    submit_parser.add_argument("--paper-dir", required=True)
    submit_parser.add_argument("--writing-root", required=True)
    submit_parser.add_argument(
        "--project-profile",
        default=None,
        help="YAML/JSON project contract; omit to use the legacy LPD-ILT layout",
    )
    submit_parser.add_argument(
        "--workspace-root",
        default=None,
        help="Project repository/workspace; overrides workspace_root in the profile",
    )
    submit_parser.add_argument(
        "--lithobench-root",
        default=None,
        help="Deprecated alias for --workspace-root",
    )
    submit_parser.add_argument("--experiment-python", required=True)
    submit_parser.add_argument("--writing-python", required=True)
    submit_parser.add_argument("--experiment-bundle", default=None)
    submit_parser.add_argument("--auto-resume", action="store_true")
    submit_parser.add_argument("--dry-run", action="store_true")
    run_parser = sub.add_parser("run-job", help="Run a previously accepted bridge job")
    run_parser.add_argument("--job", required=True)
    run_parser.add_argument("--no-execute", action="store_true")
    run_parser.add_argument("--no-resume", action="store_true")
    status_parser = sub.add_parser("status", help="Print one job state")
    status_parser.add_argument("--state", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "submit":
            result = submit(args)
        elif args.command == "run-job":
            result = run_job(
                Path(args.job),
                execute_missing=not args.no_execute,
                resume=False if args.no_resume else None,
            )
        else:
            result = _load_json(Path(args.state).resolve())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("status") not in {"FAILED", "REJECTED"} else 1
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
