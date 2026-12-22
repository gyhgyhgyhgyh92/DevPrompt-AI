"""评测运行编排：写 run → 顺序执行 cases（隔离 ForgeService + 本地模型）→ 断言 → 汇总。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, cast

from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.domain.eval.assertions import (
    evaluate_assertions,
    pass_score,
    passed_all,
)
from devprompt_ai.domain.eval.compare import compare_runs
from devprompt_ai.domain.eval.fingerprint import config_hash
from devprompt_ai.evals.arm_config import arm_cfg
from devprompt_ai.evals.fingerprint import (
    fixture_digest,
    fixture_tree_digest,
    prompt_digest,
    skill_arm_digest,
)
from devprompt_ai.harness.obs.recorded_ports import MissingRecordError
from devprompt_ai.memory.pg.eval_store import now_iso


class EvalRunService:
    def __init__(
        self,
        *,
        store: Any,
        datasets: Any,
        env: Any,
        judge: Any,
        cfg: Any,
        repo_root: Path,
    ) -> None:
        self._store = store
        self._datasets = datasets
        self._env = env
        self._judge = judge
        self._cfg = cfg
        self._repo_root = repo_root
        self._tasks: set[asyncio.Task[Any]] = set()

    def update_cfg(self, cfg: Any) -> None:
        self._cfg = cfg

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _case_skill_roots(self, case: dict[str, Any], skills: Any) -> list[str]:
        if isinstance(skills, str):
            value = skills.strip()
            if value == "off":
                return []
            raw: list[Any] = (
                [part.strip() for part in value.split(",") if part.strip()]
                if value
                else (case.get("skill_roots") or [])
            )
        elif isinstance(skills, (list, tuple)):
            raw = list(skills)
        else:
            raw = case.get("skill_roots") or []
        roots: list[str] = []
        for item in raw:
            path = Path(str(item))
            roots.append(str(path if path.is_absolute() else (self._repo_root / path).resolve()))
        return roots

    async def create_run(
        self,
        *,
        dataset_id: str,
        mode: str = "replay",
        model_id: str,
        params: dict[str, Any] | None = None,
        skills: Any = None,
        judge_model_id: str = "",
        strict: bool = True,
        judge: bool = False,
    ) -> dict[str, Any]:
        if mode not in {"replay", "record"}:
            raise DevPromptError(f"不支持的评测模式：{mode}", code=7003, context={"mode": mode})
        payload = await self._datasets.get_dataset(dataset_id)
        cases: list[dict[str, Any]] = payload["cases"]
        dataset_meta = payload["dataset"]
        # 先做本地模型校验（非回环/不存在在创建前即拒绝，不落空 run）
        cfg_obj, arm_info = arm_cfg(self._cfg, model_id, params=params, skill_roots=[])
        del cfg_obj
        skill_paths = sorted(
            {root for case in cases for root in self._case_skill_roots(case, skills)}
        )
        evidence_paths = [
            str(self._repo_root / str(case["evidence"])) for case in cases if case.get("evidence")
        ]
        config = {
            "mode": mode,
            "model_id": arm_info["model_id"],
            "provider": arm_info["provider"],
            "base_url": arm_info["base_url"],
            "params": arm_info["params"],
            "prompt_digest": prompt_digest(),
            "skill_digest": skill_arm_digest(skill_paths),
            "fixture_digest": fixture_digest(
                evidence_paths + [str(self._datasets.dataset_path(dataset_id))]
            ),
            "fixture_tree_digest": fixture_tree_digest(
                [
                    str(self._repo_root / str(case["fixture_root"]))
                    for case in cases
                    if case.get("fixture_root")
                ]
            ),
            "judge_model_id": judge_model_id or "",
            "strict": bool(strict),
            "skills": skills if isinstance(skills, (str, list)) else "",
        }
        run_id = uuid.uuid4().hex
        record = {
            "run_id": run_id,
            "dataset_id": dataset_id,
            "dataset_version": int(dataset_meta.get("version", 1)),
            "mode": mode,
            "status": "running",
            "config_hash": config_hash(config),
            "config": config,
            "started_at": now_iso(),
        }
        await self._store.create_run(record)
        self._spawn(
            self._execute_run(
                run_id,
                cases,
                mode=mode,
                model_id=str(model_id),
                params=params,
                skills=skills,
                strict=strict,
                judge=judge,
                judge_model_id=judge_model_id,
            )
        )
        record["summary"] = {}
        record["error"] = {}
        record["external_ref"] = ""
        record["parent_run_id"] = ""
        record["ended_at"] = ""
        return record

    async def _run_one(
        self,
        case: dict[str, Any],
        *,
        mode: str,
        model_id: str,
        params: dict[str, Any] | None,
        skills: Any,
        strict: bool,
    ) -> dict[str, Any]:
        case_id = str(case.get("case_id") or "")
        record_path: Path | None = None
        if mode == "record":
            evidence_rel = str(case.get("evidence") or f"eval/fixtures/{case_id}/evidence.jsonl")
            record_path = self._repo_root / evidence_rel
        try:
            outcome, output, turn_outcomes, skill_digest = await self._env.run_case(
                self._cfg,
                case,
                repo_root=self._repo_root,
                model_id=model_id,
                params=params,
                skills=skills,
                strict=strict,
                record_path=record_path,
            )
        except MissingRecordError as exc:
            return {
                "case_id": case_id,
                "status": "missing",
                "passed": False,
                "score": 0.0,
                "assertions": [],
                "output": {"error": str(exc)[:200]},
                "latency_ms": 0,
                "tokens": {},
            }
        except Exception as exc:  # noqa: BLE001 - 单 case 失败不拖垮整轮
            return {
                "case_id": case_id,
                "status": "failed",
                "passed": False,
                "score": 0.0,
                "assertions": [],
                "output": {"error": f"{type(exc).__name__}: {exc}"[:300]},
                "latency_ms": 0,
                "tokens": {},
            }
        results = evaluate_assertions(outcome, case.get("assertions") or [])
        for index, turn in enumerate(case.get("turns") or []):
            turn_assertions = turn.get("assertions") if isinstance(turn, dict) else None
            if turn_assertions and index < len(turn_outcomes):
                results.extend(evaluate_assertions(turn_outcomes[index], turn_assertions))
        passed = (
            passed_all(results)
            if results
            else (outcome.state != "ABORTED" and outcome.status in {"done", "ask", "guardrail"})
        )
        score = pass_score(results) if results else (1.0 if passed else 0.0)
        output["skill_digest"] = skill_digest
        if outcome.error:
            output["error"] = outcome.error
            passed = False
            score = 0.0
        return {
            "case_id": case_id,
            "status": "ok" if not outcome.error else "error",
            "passed": bool(passed),
            "score": float(score),
            "assertions": results,
            "output": output,
            "latency_ms": outcome.latency_ms,
            "tokens": {"llm_tokens": outcome.tokens},
        }

    async def _execute_run(
        self,
        run_id: str,
        cases: list[dict[str, Any]],
        *,
        mode: str,
        model_id: str,
        params: dict[str, Any] | None,
        skills: Any,
        strict: bool,
        judge: bool,
        judge_model_id: str,
    ) -> None:
        passed_count = 0
        failed_count = 0
        error_count = 0
        auto_escape_count = 0
        gate_counts: dict[str, int] = {}
        target_path_pass = 0
        assertions_passed = 0
        assertions_failed = 0
        quality_defects = 0
        severe_defect_cases = 0
        repair_attempts = 0
        total_tokens = 0
        total_latency = 0
        try:
            for case in cases:
                result = await self._run_one(
                    case,
                    mode=mode,
                    model_id=model_id,
                    params=params,
                    skills=skills,
                    strict=strict,
                )
                await self._store.save_result(run_id, result)
                if result["passed"]:
                    passed_count += 1
                else:
                    failed_count += 1
                if result.get("status") == "error":
                    error_count += 1
                out = result.get("output")
                if isinstance(out, dict):
                    if out.get("auto_escaped"):
                        auto_escape_count += 1
                    gate = out.get("delivery_gate")
                    if isinstance(gate, dict):
                        status = str(gate.get("status") or "")
                        if status:
                            gate_counts[status] = gate_counts.get(status, 0) + 1
                    quality = out.get("quality_report")
                    if isinstance(quality, dict):
                        raw_defects = quality.get("defects")
                        if isinstance(raw_defects, list):
                            quality_defects += len(raw_defects)
                        raw_severe = quality.get("severe")
                        if isinstance(raw_severe, list) and raw_severe:
                            severe_defect_cases += 1
                    repair_attempts += int(out.get("repair_attempts") or 0)
                for assertion in result.get("assertions") or []:
                    if not isinstance(assertion, dict):
                        continue
                    if assertion.get("pass"):
                        assertions_passed += 1
                    else:
                        assertions_failed += 1
                    if assertion.get("type") == "target_path" and assertion.get("pass"):
                        target_path_pass += 1
                total_tokens += int((result.get("tokens") or {}).get("llm_tokens") or 0)
                total_latency += int(result.get("latency_ms") or 0)
            n = len(cases)
            summary = {
                "cases": n,
                "passed": passed_count,
                "failed": failed_count,
                "pass_rate": round(passed_count / n, 4) if n else 0.0,
                "errors": error_count,
                "auto_escaped": auto_escape_count,
                "delivery_gate": gate_counts,
                "target_path_pass": target_path_pass,
                "assertions_passed": assertions_passed,
                "assertions_failed": assertions_failed,
                "quality_defects": quality_defects,
                "severe_defect_cases": severe_defect_cases,
                "repair_attempts": repair_attempts,
                "total_tokens": total_tokens,
                "avg_latency_ms": round(total_latency / n, 1) if n else 0.0,
            }
            await self._store.finish_run(run_id, status="done", summary=summary)
        except Exception as exc:  # noqa: BLE001 - 整轮异常要落库
            await self._store.finish_run(
                run_id,
                status="failed",
                summary={
                    "cases": len(cases),
                    "passed": passed_count,
                    "failed": failed_count,
                },
                error={"type": type(exc).__name__, "message": str(exc)[:300]},
            )
            return
        if judge:
            try:
                judge_result = await self._judge.judge_run(
                    run_id, judge_model_id=judge_model_id
                )
                summary["judge"] = judge_result
                if int((judge_result or {}).get("errors") or 0) > 0:
                    summary["judge_errors"] = int(judge_result.get("errors") or 0)
            except Exception as exc:  # noqa: BLE001 - Judge failure is disclosed, not hidden
                summary["judge_errors"] = 1
                summary["judge_error"] = f"{type(exc).__name__}: {exc}"[:300]
                await self._store.finish_run(run_id, status="done", summary=summary)
            else:
                await self._store.finish_run(run_id, status="done", summary=summary)

    async def wait_pending(self) -> None:
        """测试/CLI 用：等待后台任务全部结束。"""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def get_run(self, run_id: str) -> dict[str, Any]:
        run = await self._store.get_run(run_id)
        if run is None:
            raise DevPromptError("评测运行不存在", code=7004, context={"run_id": run_id})
        return cast(dict[str, Any], run)

    async def list_runs(self, *, dataset_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        return cast(
            list[dict[str, Any]],
            await self._store.list_runs(dataset_id=dataset_id, limit=limit),
        )

    async def results(self, run_id: str) -> list[dict[str, Any]]:
        await self.get_run(run_id)
        return cast(list[dict[str, Any]], await self._store.list_results(run_id))

    async def compare(self, left_id: str, right_id: str) -> dict[str, Any]:
        left = await self.get_run(left_id)
        right = await self.get_run(right_id)
        left["results"] = await self._store.list_results(left_id)
        right["results"] = await self._store.list_results(right_id)
        report = compare_runs(left, right)
        return {
            "left": {
                k: left.get(k)
                for k in ("run_id", "dataset_id", "mode", "status", "config", "summary")
            },
            "right": {
                k: right.get(k)
                for k in ("run_id", "dataset_id", "mode", "status", "config", "summary")
            },
            **report,
        }
