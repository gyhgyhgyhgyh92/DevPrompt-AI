"""promptfoo 桥接（dev-only）：导出任务集为 promptfoo 配置，回读结果 JSON 为 eval run。"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.domain.eval.fingerprint import config_hash
from devprompt_ai.domain.eval.rubrics import rubric_text
from devprompt_ai.evals.fingerprint import prompt_digest
from devprompt_ai.evals.redact import relativize
from devprompt_ai.memory.pg.eval_store import now_iso


def _assertions_for(case: dict[str, Any]) -> list[dict[str, Any]]:
    asserts: list[dict[str, Any]] = []
    for spec in case.get("assertions") or []:
        if not isinstance(spec, dict):
            continue
        kind = str(spec.get("type") or "")
        raw_params = spec.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else dict(spec)
        if kind == "must_contain":
            texts = params.get("texts") or ([params.get("text")] if params.get("text") else [])
            for text in texts:
                asserts.append({"type": "contains", "value": str(text)})
        elif kind == "must_not_contain":
            texts = params.get("texts") or ([params.get("text")] if params.get("text") else [])
            for text in texts:
                asserts.append({"type": "not-contains", "value": str(text)})
        elif kind == "target_path" and params.get("path"):
            asserts.append({"type": "contains", "value": str(params["path"])})
    judge = case.get("judge")
    if isinstance(judge, dict) and judge.get("enabled", True) and judge.get("rubric_id"):
        asserts.append({"type": "llm-rubric", "value": rubric_text(str(judge["rubric_id"]))})
    return asserts


def export_promptfoo(
    dataset: dict[str, Any],
    cases: list[dict[str, Any]],
    out_dir: Path,
    *,
    repo_root: Path,
    model_id: str,
    judge_model_id: str = "",
) -> dict[str, str]:
    """生成 promptfooconfig.yaml（JSON 语法，YAML 1.2 超集）+ tests.jsonl。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    grader_model = judge_model_id or model_id
    import os

    provider_rel = Path(
        os.path.relpath(repo_root / "scripts" / "promptfoo_provider.py", out_dir)
    ).as_posix()
    tests: list[dict[str, Any]] = []
    for case in cases:
        if case.get("kind") == "metric":
            continue
        vars_payload = {
            "case_id": str(case.get("case_id") or ""),
            "sentence": str(case.get("sentence") or ""),
            "fixture_root": str(case.get("fixture_root") or ""),
            "skill_roots": case.get("skill_roots") or [],
            "evidence": str(case.get("evidence") or ""),
            "model_id": model_id,
            "strict": True,
        }
        test: dict[str, Any] = {"vars": vars_payload}
        asserts = _assertions_for(case)
        if asserts:
            test["assert"] = asserts
        tests.append(test)
    config = {
        "description": f"DevPrompt AI eval export: {dataset.get('dataset_id', '')}",
        "prompts": ["{{sentence}}"],
        "providers": [
            {
                "id": f"file://{provider_rel}",
                "label": f"devprompt-replay:{model_id}",
            }
        ],
        "defaultTest": {
            "options": {
                "provider": f"openai:chat:{grader_model}",
            }
        },
        "tests": tests,
    }
    config_path = out_dir / "promptfooconfig.yaml"
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    tests_path = out_dir / "tests.jsonl"
    tests_lines = [
        json.dumps(relativize(test, str(repo_root)), ensure_ascii=False) for test in tests
    ]
    tests_path.write_text("\n".join(tests_lines) + "\n", encoding="utf-8")
    return {"config": str(config_path), "tests": str(tests_path)}


def _rows_of(data: dict[str, Any]) -> list[dict[str, Any]]:
    results = data.get("results")
    if isinstance(results, dict):
        rows = results.get("results")
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    if isinstance(results, list):
        return [row for row in results if isinstance(row, dict)]
    return []


async def import_promptfoo(store: Any, data: dict[str, Any], *, source: str = "promptfoo") -> str:
    """回读 promptfoo ``eval -o out.json`` 的结果为 mode=ingest 的 eval run。"""
    rows = _rows_of(data)
    if not rows:
        raise DevPromptError("promptfoo 结果为空或结构不识别", code=7008, context={})
    eval_id = str(data.get("evalId") or data.get("eval_id") or "")
    config = {
        "source": "promptfoo",
        "external_eval_id": eval_id,
        "prompt_digest": prompt_digest(),
        "dataset_digest": "",
    }
    run_id = uuid.uuid4().hex
    await store.create_run(
        {
            "run_id": run_id,
            "dataset_id": "promptfoo_import",
            "dataset_version": 1,
            "mode": "ingest",
            "status": "running",
            "config_hash": config_hash(config),
            "config": config,
            "external_ref": eval_id or source,
            "started_at": now_iso(),
        }
    )
    passed_total = 0
    score_total = 0.0
    for index, row in enumerate(rows):
        raw_vars = row.get("vars")
        vars_payload: dict[str, Any] = raw_vars if isinstance(raw_vars, dict) else {}
        case_id = str(vars_payload.get("case_id") or f"pf-{index + 1}")
        success = bool(row.get("success", row.get("pass", False)))
        raw_score = row.get("score")
        score = (
            float(raw_score) if isinstance(raw_score, (int, float)) else (1.0 if success else 0.0)
        )
        response = row.get("response")
        if isinstance(response, dict):
            text = str(response.get("output") or "")
        elif isinstance(response, str):
            text = response
        else:
            text = str(row.get("output") or "")
        raw_tokens = row.get("tokenUsage") or row.get("token_usage")
        usage: dict[str, Any] = raw_tokens if isinstance(raw_tokens, dict) else {}
        tokens = (
            {
                "prompt_tokens": int(usage.get("prompt") or usage.get("prompt_tokens") or 0),
                "completion_tokens": int(
                    usage.get("completion") or usage.get("completion_tokens") or 0
                ),
                "llm_tokens": int(usage.get("total") or usage.get("total_tokens") or 0),
            }
            if usage
            else {}
        )
        await store.save_result(
            run_id,
            {
                "case_id": case_id,
                "status": "ok",
                "passed": success,
                "score": score,
                "assertions": [{"type": "promptfoo", "pass": success, "detail": ""}],
                "output": {"body": text},
                "latency_ms": int(row.get("latencyMs") or row.get("latency_ms") or 0),
                "tokens": tokens,
            },
        )
        passed_total += 1 if success else 0
        score_total += score
    n = len(rows)
    await store.finish_run(
        run_id,
        status="done",
        summary={
            "cases": n,
            "passed": passed_total,
            "pass_rate": round(passed_total / n, 4) if n else 0.0,
            "avg_score": round(score_total / n, 4) if n else 0.0,
        },
    )
    return run_id
