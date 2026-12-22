"""LLM-as-Judge 服务：本地模型单边判定 / pairwise（换序一致性），结果落 PG。"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import Any

from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.domain.eval.models import JudgeVerdict, PairwiseVerdict
from devprompt_ai.domain.eval.rubrics import (
    JUDGE_SYSTEM,
    RUBRIC_VERSIONS,
    judge_user_prompt,
    judge_version,
    pairwise_user_prompt,
    rubric_text,
)
from devprompt_ai.evals.arm_config import judge_cfg
from devprompt_ai.memory.pg.eval_store import now_iso


def output_text(output: dict[str, Any]) -> str:
    """从落库输出中提取待评文本（方案正文优先，纯回答次之）。"""
    body = str(output.get("body") or "")
    if body.strip():
        title = str(output.get("title") or "").strip()
        changes = output.get("changes") or []
        parts = [part for part in (title, body, "\n".join(str(c) for c in changes)) if part]
        return "\n\n".join(parts)
    reply = str(output.get("reply_text") or "")
    if reply.strip():
        return reply
    return ""


class LLMJudge:
    """单边 Judge：rubric + 输出 → JudgeVerdict（失败重试 1 次）。"""

    def __init__(self, cfg: Any, rubric_id: str) -> None:
        self._cfg = cfg
        self._rubric_id = rubric_id

    async def judge(
        self, *, rubric_id: str, sentence: str, output: str, evidence: str = ""
    ) -> JudgeVerdict:
        from devprompt_ai.harness.llm import chat_structured

        system = JUDGE_SYSTEM
        user = judge_user_prompt(rubric_id, sentence, output, evidence)
        last_exc: Exception | None = None
        for _attempt in range(2):
            try:
                return await chat_structured(self._cfg, JudgeVerdict, system, user)
            except Exception as exc:  # noqa: BLE001 - 统一收敛为 7006
                last_exc = exc
        raise DevPromptError(
            f"Judge 调用失败：{last_exc}", code=7006, context={"rubric_id": rubric_id}
        )


class JudgeService:
    def __init__(self, store: Any, datasets: Any, cfg: Any) -> None:
        self._store = store
        self._datasets = datasets
        self._cfg = cfg
        self._tasks: set[asyncio.Task[Any]] = set()

    def update_cfg(self, cfg: Any) -> None:
        self._cfg = cfg

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _resolve(
        self, *, run: dict[str, Any], rubric_id: str, judge_model_id: str
    ) -> tuple[Any, str, str]:
        if rubric_id not in RUBRIC_VERSIONS:
            raise DevPromptError(f"未知 rubric：{rubric_id}", code=7006, context={})
        arm_model = str((run.get("config") or {}).get("model_id") or "")
        if not arm_model:
            raise DevPromptError("运行缺少本地模型标识，无法判定", code=7006, context={})
        cfg, info = judge_cfg(self._cfg, judge_model_id=judge_model_id, arm_model_id=arm_model)
        version = judge_version(rubric_id, str(info["model_id"]), info.get("params"))
        return cfg, version, str(info["model_id"])

    async def judge_run(
        self, run_id: str, *, rubric_id: str = "", judge_model_id: str = ""
    ) -> dict[str, Any]:
        run = await self._store.get_run(run_id)
        if run is None:
            raise DevPromptError("评测运行不存在", code=7004, context={"run_id": run_id})
        base_rubric = rubric_id or "plan_quality"
        if base_rubric not in RUBRIC_VERSIONS:
            raise DevPromptError(f"未知 rubric：{base_rubric}", code=7006, context={})
        resolved: dict[str, tuple[Any, str, str]] = {}

        def _for(rid: str) -> tuple[Any, str, str]:
            effective = rid if rid in RUBRIC_VERSIONS else base_rubric
            if effective not in resolved:
                resolved[effective] = self._resolve(
                    run=run, rubric_id=effective, judge_model_id=judge_model_id
                )
            return resolved[effective]

        cfg, version, model = _for(base_rubric)
        results = await self._store.list_results(run_id)
        sentences: dict[str, str] = {}
        case_rubrics: dict[str, str] = {}
        try:
            dataset = await self._datasets.get_dataset(str(run.get("dataset_id") or ""))
            for case in dataset["cases"]:
                cid = str(case.get("case_id"))
                sentences[cid] = str(case.get("sentence") or "")
                judge_cfg_raw = case.get("judge")
                if isinstance(judge_cfg_raw, dict) and judge_cfg_raw.get("rubric_id"):
                    case_rubrics[cid] = str(judge_cfg_raw["rubric_id"])
        except Exception:  # noqa: BLE001 - ingest/custom datasets may have no local source
            pass
        judges: dict[str, LLMJudge] = {}
        judged = 0
        errors = 0
        versions: set[str] = set()
        for result in results:
            case_id = str(result.get("case_id") or "")
            sentence = sentences.get(case_id, "")
            effective = rubric_id or case_rubrics.get(case_id) or base_rubric
            cfg, version, model = _for(effective)
            versions.add(version)
            if effective not in judges:
                judges[effective] = LLMJudge(cfg, effective)
            judge = judges[effective]
            raw_output = result.get("output") or {}
            text = output_text(raw_output if isinstance(raw_output, dict) else {})
            evidence = (
                str(raw_output.get("judge_evidence") or "")
                if isinstance(raw_output, dict)
                else ""
            )
            verdict = "error"
            reason = ""
            if not text.strip():
                reason = "输出为空，无法判定"
            else:
                try:
                    verdict_obj = await judge.judge(
                        rubric_id=effective,
                        sentence=sentence,
                        output=text,
                        evidence=evidence[:16000],
                    )
                    verdict = "pass" if verdict_obj.passed else "fail"
                    reason = verdict_obj.reason[:300]
                except DevPromptError as exc:
                    errors += 1
                    reason = str(exc)[:300]
            if verdict != "error":
                judged += 1
            await self._store.save_verdict(
                {
                    "verdict_id": uuid.uuid4().hex,
                    "run_id": run_id,
                    "case_id": case_id,
                    "judge_version": version,
                    "rubric_version": RUBRIC_VERSIONS.get(effective, "v1"),
                    "model": model,
                    "swap_order": 0,
                    "verdict": verdict,
                    "consistent": verdict != "error",
                    "reason": reason,
                    "raw_hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
                    "created_at": now_iso(),
                }
            )
        return {
            "judge_version": version if len(versions) <= 1 else "",
            "judge_versions": sorted(versions),
            "model": model,
            "judged": judged,
            "errors": errors,
        }

    async def schedule_judge(
        self, run_id: str, *, rubric_id: str = "", judge_model_id: str = ""
    ) -> dict[str, Any]:
        run = await self._store.get_run(run_id)
        if run is None:
            raise DevPromptError("评测运行不存在", code=7004, context={"run_id": run_id})
        base = rubric_id if rubric_id in RUBRIC_VERSIONS else "plan_quality"
        _cfg, version, model = self._resolve(
            run=run, rubric_id=base, judge_model_id=judge_model_id
        )
        self._spawn(self.judge_run(run_id, rubric_id=rubric_id, judge_model_id=judge_model_id))
        return {
            "status": "scheduled",
            "judge_version": version,
            "model": model,
            "rubric_id": rubric_id or "auto",
        }

    async def _structured_retry(
        self, cfg: Any, output_type: type[Any], system: str, user: str
    ) -> Any:
        from devprompt_ai.harness.llm import chat_structured

        last_exc: Exception | None = None
        for _attempt in range(2):
            try:
                return await chat_structured(cfg, output_type, system, user)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        raise DevPromptError(f"Judge 调用失败：{last_exc}", code=7006, context={})

    async def judge_pair(
        self,
        *,
        rubric_id: str,
        sentence: str,
        left: str,
        right: str,
        arm_model_id: str,
        judge_model_id: str = "",
    ) -> dict[str, Any]:
        """Pairwise：A/B 与 B/A 各判一次，映射回原序比较一致性（位置偏差检测）。"""
        if rubric_id not in RUBRIC_VERSIONS:
            raise DevPromptError(f"未知 rubric：{rubric_id}", code=7006, context={})
        cfg, info = judge_cfg(self._cfg, judge_model_id=judge_model_id, arm_model_id=arm_model_id)
        prompt_ab = pairwise_user_prompt(rubric_id, sentence, left, right)
        prompt_ba = pairwise_user_prompt(rubric_id, sentence, right, left)
        first = await self._structured_retry(cfg, PairwiseVerdict, JUDGE_SYSTEM, prompt_ab)
        second = await self._structured_retry(cfg, PairwiseVerdict, JUDGE_SYSTEM, prompt_ba)
        mapped_second = {"A": "B", "B": "A", "tie": "tie"}[second.winner]
        consistent = first.winner == mapped_second
        return {
            "winner": first.winner if consistent else "flaky",
            "consistent": consistent,
            "left_wins": int(first.winner == "A"),
            "right_wins": int(first.winner == "B"),
            "ties": int(first.winner == "tie"),
            "model": info["model_id"],
            "rubric_text_len": len(rubric_text(rubric_id)),
        }
