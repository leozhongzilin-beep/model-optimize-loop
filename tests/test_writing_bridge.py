from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import orchestration.writing_bridge as writing_bridge
from orchestration.writing_bridge import (
    BridgeProjectProfile,
    ConfigSeedSweepRequestAdapter,
    LithoBenchRequestAdapter,
    normalize_request,
    run_job,
)


def _write_run(
    root: Path,
    experiment_id: str,
    *,
    seed: int,
    hidden: int,
    score: float,
    edge: float = 0.2,
    results_root: str = "runs/agent_experiments",
    result_file: str = "result.json",
    config_file: str = "generated_config.json",
) -> None:
    run_dir = root / results_root / experiment_id
    run_dir.mkdir(parents=True)
    config = {
        "model": {"hidden_channels": hidden, "dual_channels": 5, "stages": 3, "residual_blocks": 3},
        "loss": {
            "worst_corner": 0.4,
            "edge_nominal": edge,
            "edge_all_corners": 0.15,
            "pvband": 0.25,
        },
        "train": {"seed": seed, "epochs": 8, "learning_rate": 0.0003},
        "data": {"train_limit": 512, "val_limit": 128},
    }
    (run_dir / config_file).write_text(json.dumps(config), encoding="utf-8")
    (run_dir / result_file).write_text(json.dumps({
        "status": "completed",
        "experiment_id": experiment_id,
        "created_at_utc": f"2026-08-0{seed - 2025}T00:00:00Z",
        "budget": "promotion",
        "normalized_changes": {
            "model.hidden_channels": hidden,
            "loss.edge_nominal": edge,
            "loss.worst_corner": 0.4,
            "loss.edge_all_corners": 0.15,
            "train.learning_rate": 0.0003,
            "train.seed": seed,
        },
        "objective": {"normalized_score": score, "passed": True},
        "official_evaluation": {"mean": {"l2": 40000, "pvb": 39000, "epe": 8}},
    }), encoding="utf-8")


def _search_space(root: Path) -> None:
    config_dir = root / "pw_lpd_ilt" / "configs"
    config_dir.mkdir(parents=True)
    (config_dir / "search_space_seedavg.json").write_text(json.dumps({
        "search_parameters": [
            {"config_path": "model.hidden_channels"},
            {"config_path": "model.dual_channels"},
            {"config_path": "model.stages"},
            {"config_path": "model.residual_blocks"},
            {"config_path": "loss.worst_corner"},
            {"config_path": "loss.edge_nominal"},
            {"config_path": "loss.edge_all_corners"},
            {"config_path": "train.learning_rate"},
            {"config_path": "train.seed"},
        ]
    }), encoding="utf-8")
    (config_dir / "fixed_protocol.json").write_text("{}", encoding="utf-8")


def test_project_profile_controls_paths_runner_and_result_filenames(tmp_path: Path):
    workspace = tmp_path / "member-method"
    config_dir = workspace / "method_x" / "experiment_contract"
    config_dir.mkdir(parents=True)
    (config_dir / "search.json").write_text(json.dumps({
        "search_parameters": [
            {"config_path": "model.hidden_channels"},
            {"config_path": "loss.edge_nominal"},
            {"config_path": "train.learning_rate"},
            {"config_path": "train.seed"},
        ]
    }), encoding="utf-8")
    (config_dir / "protocol.json").write_text("{}", encoding="utf-8")
    _write_run(
        workspace,
        "METHODX_seed2026",
        seed=2026,
        hidden=24,
        score=0.94,
        results_root="outputs/writer_runs",
        result_file="metrics.json",
        config_file="resolved_config.json",
    )
    profile_path = tmp_path / "method_x.yaml"
    profile_path.write_text(
        """schema_version: '1.0'
project_id: method-x
goal_id: GOAL-METHOD-X
adapter: config_seed_sweep
runner:
  module: method_x.run_experiment
experiment:
  search_space: method_x/experiment_contract/search.json
  fixed_protocol: method_x/experiment_contract/protocol.json
results:
  root: outputs/writer_runs
  result_file: metrics.json
  config_file: resolved_config.json
bundle:
  exporter: registry
""",
        encoding="utf-8",
    )

    profile = BridgeProjectProfile.load(profile_path, workspace_root=workspace)
    request = normalize_request({
        "request_id": "WR-METHOD-X",
        "baseline_run_id": "METHODX_seed2026",
        "seeds": [2026, 2027],
        "required_metrics": ["normalized_score"],
    })
    plan = ConfigSeedSweepRequestAdapter(
        workspace, tmp_path / "job", profile
    ).resolve(request)

    assert plan["project_id"] == "method-x"
    assert plan["runner_module"] == "method_x.run_experiment"
    assert plan["runs"][0]["result_path"].endswith("metrics.json")
    assert plan["missing_runs"][0]["seed"] == 2027
    command = writing_bridge._build_runner_command(
        profile, Path("python.exe"), plan, plan["missing_runs"][0]
    )
    assert command[1:3] == ["-m", "method_x.run_experiment"]
    assert command[-2:] == ["--protocol", str(config_dir / "protocol.json")]


def test_submit_parser_accepts_generic_project_arguments():
    args = writing_bridge.build_parser().parse_args([
        "submit",
        "--request-file", "request.json",
        "--paper-dir", "paper",
        "--writing-root", "writer",
        "--project-profile", "projects/member.yaml",
        "--workspace-root", "member-workspace",
        "--experiment-python", "experiment-python",
        "--writing-python", "writing-python",
    ])

    assert args.project_profile == "projects/member.yaml"
    assert args.workspace_root == "member-workspace"
    assert args.lithobench_root is None


def test_run_job_uses_frozen_generic_profile(tmp_path: Path):
    workspace = tmp_path / "member-workspace"
    config_dir = workspace / "method_y" / "configs"
    config_dir.mkdir(parents=True)
    (config_dir / "search.json").write_text(json.dumps({
        "search_parameters": [
            {"config_path": "model.hidden_channels"},
            {"config_path": "loss.edge_nominal"},
            {"config_path": "train.learning_rate"},
            {"config_path": "train.seed"},
        ]
    }), encoding="utf-8")
    (config_dir / "protocol.json").write_text("{}", encoding="utf-8")
    _write_run(
        workspace,
        "METHODY_seed2026",
        seed=2026,
        hidden=24,
        score=0.91,
        results_root="artifacts/experiments",
        result_file="summary.json",
        config_file="config.json",
    )
    profile = BridgeProjectProfile.from_mapping({
        "project_id": "method-y",
        "goal_id": "GOAL-METHOD-Y",
        "adapter": "config_seed_sweep",
        "runner": {"module": "method_y.runner"},
        "experiment": {
            "search_space": "method_y/configs/search.json",
            "fixed_protocol": "method_y/configs/protocol.json",
        },
        "results": {
            "root": "artifacts/experiments",
            "result_file": "summary.json",
            "config_file": "config.json",
        },
        "bundle": {"exporter": "registry"},
    }, workspace_root=workspace)

    loop = tmp_path / "loop"
    paper = tmp_path / "paper"
    paper.mkdir()
    job_dir = loop / "state" / "writing_bridge" / "jobs" / "method-y--request"
    state_path = job_dir / "state.json"
    job_dir.mkdir(parents=True)
    job = {
        "schema_version": "1.0",
        "job_id": "method-y--request",
        "request": {
            "request_id": "WR-METHOD-Y",
            "baseline_run_id": "METHODY_seed2026",
            "seeds": [2026],
            "required_metrics": ["normalized_score"],
        },
        "goal_id": "GOAL-METHOD-Y",
        "project": profile.to_mapping(),
        "workspace_root": str(workspace),
        "loop_root": str(loop),
        "paper_dir": str(paper),
        "writing_root": str(tmp_path / "writer"),
        "experiment_python": str(Path(__file__)),
        "writing_python": str(Path(__file__)),
        "experiment_bundle": None,
        "auto_resume": False,
        "bridge_experiment_id": "BRIDGE-METHOD-Y",
        "state_path": str(state_path),
    }
    job_path = job_dir / "job.json"
    job_path.write_text(json.dumps(job), encoding="utf-8")

    state = run_job(job_path, resume=False)

    assert state["status"] == "COMPLETED"
    response = json.loads((job_dir / "response.json").read_text(encoding="utf-8"))
    assert response["provenance"]["project_id"] == "method-y"
    assert response["provenance"]["runner_module"] == "method_y.runner"
    assert response["metrics"]["normalized_score"] == 0.91


def test_normalize_legacy_request_and_reuse_existing_seeds(tmp_path: Path):
    litho = tmp_path / "lithobench"
    _search_space(litho)
    for seed, score in ((2026, 0.940), (2027, 0.934), (2028, 0.995)):
        _write_run(litho, f"P6_seed{seed}", seed=seed, hidden=24, score=score)
    # A one-off hc24 run happens to round exactly to the reported mean.  The
    # resolver must still prefer the three-seed family with stronger provenance.
    _write_run(litho, "unrelated_one_off", seed=2026, hidden=24, score=0.957, edge=0.15)

    request = normalize_request({
        "request_id": "WR-EXP-TEST",
        "type": "ABLATION",
        "experiment": "Run hc24 with the same 5 seeds (2026-2030) and report Score.",
        "question": "The hc24 baseline mean is 0.957; compare it to hc32.",
        "hypothesis": "The seed-averaged comparison resolves the claim.",
    })
    plan = LithoBenchRequestAdapter(litho, tmp_path / "job").resolve(request)

    assert request["seeds"] == [2026, 2027, 2028, 2029, 2030]
    assert plan["source_experiment_id"] == "P6_seed2026"
    assert [item["seed"] for item in plan["runs"] if item["reused"]] == [2026, 2027, 2028]
    assert [item["seed"] for item in plan["missing_runs"]] == [2029, 2030]
    spec = json.loads(Path(plan["missing_runs"][0]["spec_path"]).read_text(encoding="utf-8"))
    assert spec["changes"]["train.seed"] == 2029
    assert spec["changes"]["model.hidden_channels"] == 24


def test_streamed_run_survives_characters_missing_from_worker_code_page(
    tmp_path: Path,
    monkeypatch,
):
    class StrictGbkStream:
        encoding = "gbk"

        def __init__(self) -> None:
            self.parts: list[str] = []

        def write(self, value: str) -> None:
            value.encode(self.encoding)
            self.parts.append(value)

        def flush(self) -> None:
            pass

    worker_stdout = StrictGbkStream()
    monkeypatch.setattr(writing_bridge.sys, "stdout", worker_stdout)
    log_path = tmp_path / "combined.log"

    return_code, tail = writing_bridge._run_streamed(
        [sys.executable, "-c", "print('中文路径：\\ufffd')"],
        tmp_path,
        log_path,
    )

    assert return_code == 0
    assert "中文路径：�" in tail
    assert "中文路径：�" in log_path.read_text(encoding="utf-8")
    assert "\\ufffd" in "".join(worker_stdout.parts)


def test_completed_bridge_result_with_materialized_defaults_is_reused(tmp_path: Path):
    litho = tmp_path / "lithobench"
    _search_space(litho)
    for seed, score in ((2026, 0.940), (2027, 0.934), (2028, 0.995)):
        _write_run(litho, f"P6_seed{seed}", seed=seed, hidden=24, score=score)
    experiment_id = "WRITE_WR-EXP-REUSE_seed2029"
    _write_run(litho, experiment_id, seed=2029, hidden=24, score=0.951)
    run_dir = litho / "runs" / "agent_experiments" / experiment_id
    config_path = run_dir / "generated_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["loss"].update({"iou": 0.0, "ssim": 0.0})
    config["model"].update({"pcgrad_lambda": 1.0})
    config["train"].update({"lr_schedule": "none", "lr_warmup_epochs": 0})
    config_path.write_text(json.dumps(config), encoding="utf-8")
    result_path = run_dir / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["parent_experiment_id"] = "P6_seed2026"
    result_path.write_text(json.dumps(result), encoding="utf-8")
    (run_dir / "failure.json").write_text(
        json.dumps({"status": "failed", "message": "[Errno 32] Broken pipe"}),
        encoding="utf-8",
    )

    request = normalize_request({
        "request_id": "WR-EXP-REUSE-COMPLETED",
        "type": "ABLATION",
        "experiment": "Run hc24 with seeds 2026-2030 and report Score.",
        "seeds": [2026, 2027, 2028, 2029, 2030],
    })
    plan = LithoBenchRequestAdapter(litho, tmp_path / "job").resolve(request)

    assert [item["seed"] for item in plan["runs"] if item["reused"]] == [2026, 2027, 2028, 2029]
    assert [item["seed"] for item in plan["missing_runs"]] == [2030]


def test_run_job_aggregates_registers_and_returns_evidence_without_gpu(tmp_path: Path):
    litho = tmp_path / "lithobench"
    _search_space(litho)
    scores = {2026: 0.940, 2027: 0.934, 2028: 0.995, 2029: 0.960, 2030: 0.950}
    for seed, score in scores.items():
        _write_run(litho, f"P6_seed{seed}", seed=seed, hidden=24, score=score)

    loop = tmp_path / "loop"
    paper = tmp_path / "paper"
    paper.mkdir()
    job_dir = loop / "state" / "writing_bridge" / "jobs" / "WR-EXP-E2E"
    preflight_dir = loop / "state" / "preflight_domains" / "test-domain"
    preflight_dir.mkdir(parents=True)
    (preflight_dir / "constitution_manifest.json").write_text(
        json.dumps({"constitution_version": 1}),
        encoding="utf-8",
    )
    state_path = job_dir / "state.json"
    job = {
        "schema_version": "1.0",
        "job_id": "WR-EXP-E2E",
        "request": {
            "request_id": "WR-EXP-E2E",
            "type": "CONFIRMATION_RUN",
            "question": "Compare hc24 with hc32's 5-seed mean of 0.9445.",
            "hypothesis": "The five-seed mean resolves the width claim.",
            "baseline_run_id": "P6_seed2026",
            "seeds": [2026, 2027, 2028, 2029, 2030],
            "required_metrics": ["normalized_score"],
        },
        "goal_id": "GOAL-ILT-001",
        "loop_root": str(loop),
        "paper_dir": str(paper),
        "writing_root": str(tmp_path / "writer"),
        "lithobench_root": str(litho),
        "experiment_python": str(Path(__file__)),
        "writing_python": str(Path(__file__)),
        "experiment_bundle": None,
        "auto_resume": False,
        "bridge_experiment_id": "BRIDGE-E2E",
        "preflight_state_dir": str(preflight_dir),
        "state_path": str(state_path),
    }
    job_dir.mkdir(parents=True)
    job_path = job_dir / "job.json"
    job_path.write_text(json.dumps(job), encoding="utf-8")

    state = run_job(job_path, resume=False)
    assert state["status"] == "COMPLETED"
    response = json.loads((job_dir / "response.json").read_text(encoding="utf-8"))
    assert response["aggregate_results"]["seed_count"] == 5
    assert response["metrics"]["normalized_score"] == sum(scores.values()) / 5
    assert len((paper / "EXPERIMENT_RESPONSES.jsonl").read_text(encoding="utf-8").splitlines()) == 1

    conn = sqlite3.connect(loop / "registry" / "experiments.db")
    assert conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0] == 5
    assert conn.execute(
        "SELECT DISTINCT constitution_version FROM experiments"
    ).fetchall() == [("1",)]
    conn.close()
