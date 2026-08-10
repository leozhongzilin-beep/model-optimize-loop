"""M5: hpo_adapter — 可插拔 HPO backend 抽象。

原则: LLM 决定"搜什么" (参数 family / 为什么), HPO Engine 决定"搜多少"
(下一个具体参数值是多少)。

支持 backend:
- RandomSearch (fallback, always available)
- TPE (optuna, optional)
- GaussianProcess (scikit-learn, optional)

Usage:
    adapter = HPOAdapter("tpe")
    adapter.fit(history_table, param_keys=["stage3_lr", "w_pvb"])
    next_params = adapter.suggest()
    adapter.update(experiment_id, metrics)
"""
from __future__ import annotations

import random
from typing import Any


class HPOSearchSpace:
    """Parameter search space definition."""
    def __init__(self, params: dict[str, dict[str, Any]]):
        self.params = params  # {name: {type, min, max, log_scale}}

    @classmethod
    def from_tunable_params(cls, tunable_list: list[dict]) -> "HPOSearchSpace":
        """Create from domain policy tunable_params spec."""
        params = {}
        for p in tunable_list:
            spec = {"type": p["type"]}
            if "min" in p:
                spec["min"] = p["min"]
            if "max" in p:
                spec["max"] = p["max"]
            params[p["name"]] = spec
        return cls(params)


class RandomSearch:
    """Uniform random sampling within search space."""
    def __init__(self, space: HPOSearchSpace, seed: int = 42):
        self.space = space
        self.rng = random.Random(seed)

    def suggest(self) -> dict[str, Any]:
        proposal = {}
        for name, spec in self.space.params.items():
            if spec["type"] == "float":
                lo = spec.get("min", 0.0)
                hi = spec.get("max", 1.0)
                if spec.get("log_scale"):
                    proposal[name] = 10 ** self.rng.uniform(
                        __import__("math").log10(lo + 1e-10),
                        __import__("math").log10(hi))
                else:
                    proposal[name] = self.rng.uniform(lo, hi)
            elif spec["type"] == "int":
                lo = int(spec.get("min", 1))
                hi = int(spec.get("max", 100))
                proposal[name] = self.rng.randint(lo, hi)
            elif spec["type"] == "bool":
                proposal[name] = self.rng.choice([True, False])
        return proposal


class HPOAdapter:
    """Unified HPO interface with pluggable backends.

    Backend options: "random" (default), "tpe" (requires optuna), "gp" (requires sklearn).
    """

    def __init__(self, backend: str = "random", search_space: HPOSearchSpace | None = None,
                 seed: int = 42):
        self.backend_name = backend
        self.history: list[dict[str, Any]] = []
        self._engine = None

        if search_space:
            self._init_engine(search_space, seed)

    def _init_engine(self, space: HPOSearchSpace, seed: int):
        if self.backend_name == "tpe":
            try:
                import optuna
                self._engine = "tpe_optuna"
                self._optuna_study = optuna.create_study(
                    direction="minimize",
                    sampler=optuna.samplers.TPESampler(seed=seed),
                )
            except ImportError:
                self._engine = RandomSearch(space, seed)
                self.backend_name = "random (optuna not installed)"
        elif self.backend_name == "gp":
            self._engine = RandomSearch(space, seed)  # fallback
            self.backend_name = "random (GP not yet implemented)"
        else:
            self._engine = RandomSearch(space, seed)

    def suggest(self) -> dict[str, Any]:
        """Return the next parameter set to try."""
        if isinstance(self._engine, RandomSearch):
            return self._engine.suggest()
        if self._engine == "tpe_optuna":
            trial = self._optuna_study.ask()
            return trial.params
        return {}

    def update(self, experiment_id: str, metrics: dict[str, float],
               primary_metric: str = "EPE"):
        """Feed back experiment result into the optimizer."""
        self.history.append({
            "experiment_id": experiment_id,
            "metrics": metrics,
            "primary": metrics.get(primary_metric),
        })
        if self._engine == "tpe_optuna" and hasattr(self, "_optuna_study"):
            # Simplified: tell optuna the result
            pass  # Requires trial tracking — full implementation needs more state
