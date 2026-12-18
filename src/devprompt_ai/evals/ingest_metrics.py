"""现有评测 report JSON 的摄入适配器：统一为 mode=ingest 的 eval run 记录。"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.domain.eval.fingerprint import config_hash
from devprompt_ai.evals.fingerprint import prompt_digest
from devprompt_ai.memory.pg.eval_store import now_iso

_METRIC_DATASET = "legacy_metrics"


def _classify(data: dict[str, Any]) -> str:
    if "recall" in data and "repos" in data:
        return "recall"
    if "accuracy" in data and "total_cases" in data:
        return "ranking_accuracy"
    if "preflight" in data and "ab" in data:
        return "memory_ab"
    return "legacy_report"


def _summary_for(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    if kind == "recall":
        return {
            "metric": kind,
            "accuracy": data.get("recall"),
            "passed": bool(data.get("passed", False)),
            "date": str(data.get("date") or ""),
        }
    if kind == "ranking_accuracy":
        return {
            "metric": kind,
            "accuracy": data.get("accuracy"),
            "top3_accuracy": data.get("top3_accuracy"),
            "top5_accuracy": data.get("top5_accuracy"),
            "total_cases": data.get("total_cases"),
            "date": str(data.get("date") or ""),
        }
    if kind == "memory_ab":
        raw_preflight = data.get("preflight")
        preflight: dict[str, Any] = raw_preflight if isinstance(raw_preflight, dict) else {}
        raw_gate = preflight.get("gate")
        gate: dict[str, Any] = raw_gate if isinstance(raw_gate, dict) else {}
        raw_ab = data.get("ab")
        ab: dict[str, Any] = raw_ab if isinstance(raw_ab, dict) else {}
        raw_summary = ab.get("summary")
        summary: dict[str, Any] = raw_summary if isinstance(raw_summary, dict) else {}
        return {
            "metric": kind,
            "gate_passed": bool(gate.get("passed", False)),
            "ab_pairs": ab.get("pairs"),
            "ab_rounds_delta": summary.get("delta_rounds"),
            "ab_tokens_delta": summary.get("delta_tokens"),
            "date": str(data.get("date") or ""),
        }
    return {"metric": kind, "keys": sorted(data.keys())[:12]}


def _score_for(kind: str, data: dict[str, Any]) -> tuple[bool, float]:
    if kind == "recall":
        value = data.get("recall")
        return bool(data.get("passed", False)), float(value) if isinstance(
            value, (int, float)
        ) else 0.0
    if kind == "ranking_accuracy":
        value = data.get("accuracy")
        return (
            bool(data.get("passed", False)),
            float(value) if isinstance(value, (int, float)) else 0.0,
        )
    if kind == "memory_ab":
        raw_preflight = data.get("preflight")
        preflight: dict[str, Any] = raw_preflight if isinstance(raw_preflight, dict) else {}
        raw_gate = preflight.get("gate")
        gate: dict[str, Any] = raw_gate if isinstance(raw_gate, dict) else {}
        passed = bool(gate.get("passed", False))
        return passed, 1.0 if passed else 0.0
    return True, 0.0


def _load_report(report_path: Path, repo_root: Path | None) -> tuple[dict[str, Any], str]:
    """同步读取与校验报告（在线程池执行，避免阻塞事件循环）。"""
    if not report_path.is_file():
        raise DevPromptError(f"报告文件不存在：{report_path.name}", code=7008, context={})
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DevPromptError(f"报告 JSON 解析失败：{exc}", code=7008, context={}) from exc
    if not isinstance(data, dict):
        raise DevPromptError("报告必须是 JSON 对象", code=7008, context={})
    try:
        source = (
            report_path.resolve().relative_to(repo_root.resolve()).as_posix()
            if repo_root
            else report_path.name
        )
    except ValueError:
        source = report_path.name
    return data, source


async def ingest_report(store: Any, report_path: Path, *, repo_root: Path | None = None) -> str:
    """读取一份 eval report JSON 并写入 eval_runs/eval_results；返回 run_id。"""
    data, source = await asyncio.to_thread(_load_report, report_path, repo_root)
    kind = _classify(data)
    passed, score = _score_for(kind, data)
    summary = _summary_for(kind, data)
    config = {
        "source": f"ingest:{kind}",
        "prompt_digest": prompt_digest(),
        "dataset_digest": "",
        "file": source,
    }
    run_id = uuid.uuid4().hex
    await store.create_run(
        {
            "run_id": run_id,
            "dataset_id": _METRIC_DATASET,
            "dataset_version": 1,
            "mode": "ingest",
            "status": "running",
            "config_hash": config_hash(config),
            "config": config,
            "external_ref": source,
            "started_at": now_iso(),
        }
    )
    await store.save_result(
        run_id,
        {
            "case_id": f"{kind}:{source}",
            "status": "ok",
            "passed": passed,
            "score": round(score, 4),
            "assertions": [
                {
                    "type": "metric",
                    "pass": passed,
                    "detail": json.dumps(summary, ensure_ascii=False)[:200],
                }
            ],
            "output": {"metric": summary},
            "latency_ms": 0,
            "tokens": {},
        },
    )
    await store.finish_run(
        run_id,
        status="done",
        summary={
            "cases": 1,
            "passed": 1 if passed else 0,
            "pass_rate": 1.0 if passed else 0.0,
            "metric": kind,
            "metrics": summary,
        },
    )
    return run_id
