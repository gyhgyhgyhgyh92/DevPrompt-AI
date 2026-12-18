"""评测模块装配（与 obs/registry.py 同构，可运行期开关）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from devprompt_ai.config import AppConfig
from devprompt_ai.evals.calibration_service import CalibrationService
from devprompt_ai.evals.dataset_service import DatasetService
from devprompt_ai.evals.judge_service import JudgeService
from devprompt_ai.evals.replay_env import EvalReplayEnv
from devprompt_ai.evals.run_service import EvalRunService
from devprompt_ai.memory.pg.eval_store import PgEvalStore


@dataclass
class EvalModules:
    cfg: AppConfig
    store: PgEvalStore
    datasets: DatasetService
    env: EvalReplayEnv
    judge: JudgeService
    runs: EvalRunService
    calibrations: CalibrationService
    enabled: bool = True

    async def startup(self) -> None:
        await self.store.init_schema()

    def apply_settings(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.enabled = bool(cfg.eval_enabled)
        self.judge.update_cfg(cfg)
        self.runs.update_cfg(cfg)


def build_eval_modules(cfg: AppConfig, pool: Any) -> EvalModules:
    store = PgEvalStore(pool)
    datasets = DatasetService(store)
    env = EvalReplayEnv()
    judge = JudgeService(store, datasets, cfg)
    runs = EvalRunService(
        store=store,
        datasets=datasets,
        env=env,
        judge=judge,
        cfg=cfg,
        repo_root=datasets.repo_root,
    )
    calibrations = CalibrationService(store)
    return EvalModules(
        cfg=cfg,
        store=store,
        datasets=datasets,
        env=env,
        judge=judge,
        runs=runs,
        calibrations=calibrations,
        enabled=bool(cfg.eval_enabled),
    )
