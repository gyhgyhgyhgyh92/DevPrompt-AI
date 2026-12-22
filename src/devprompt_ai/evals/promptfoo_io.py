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


def _meta_expr(key: str) -> str:
    return '(context.get("metadata") or {}).get("' + key + '")'


def _py(value: str) -> dict[str, Any]:
    return {"type": "python", "value": value}


def _rubric_prompt() -> str:
    """llm-rubric 的评审提示：显式 JSON 契约（pass/score/reason）。

    promptfoo 默认评审提示只要求 {reason, pass, score}，本地思考模型常改写成
    列表或字符串（实测返回 `"[...]"`），导致解析失败、整条断言误判为 fail。
    这里显式给出契约与「只输出一个 JSON 对象」约束。

    必须传 JSON **字符串**：promptfoo 会先 JSON.parse 再逐条渲染模板；
    传 list 会走 nunjucks 分支把消息渲染成 "[object Object]"，模型收到无意义提示。
    """
    messages = [
        {
            "role": "system",
            "content": (
                "你是严格的离线评测裁判。只依据评分标准判定待评输出，逐项核对标准中的必要条件；"
                "不要因为方案不是最优工程实践、风格或命名偏好就判 fail；不要推测真实执行效果。"
                "只输出一个 JSON 对象，形如 "
                '{"pass": true 或 false, "score": 0 或 1, "reason": "不超过 200 字的理由"}。'
            ),
        },
        {
            "role": "user",
            "content": "<Output>\n{{output}}\n</Output>\n<Rubric>\n{{rubric}}\n</Rubric>",
        },
    ]
    return json.dumps(messages, ensure_ascii=False)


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
            expected = str(params["path"]).strip().replace("\\", "/").lstrip("./")
            actual = (
                f'str({_meta_expr("target_path")} or "").strip()'
                '.replace("\\\\", "/").lstrip("./")'
            )
            asserts.append(_py(f"{actual} == {json.dumps(expected)}"))
        elif kind == "state":
            allowed = params.get("in")
            if allowed is None and params.get("equals") is not None:
                allowed = [params["equals"]]
            allowed_list = [str(item) for item in (allowed or [])]
            state_expr = f'str({_meta_expr("state")} or "") in '
            assert_list = json.dumps(allowed_list, ensure_ascii=False)
            asserts.append(_py(state_expr + assert_list))
        elif kind == "stop_reason":
            allowed_raw = params.get("in") or params.get("equals") or []
            allowed = [
                str(item)
                for item in (allowed_raw if isinstance(allowed_raw, list) else [allowed_raw])
                if str(item)
            ]
            asserts.append(
                _py(
                    f'str({_meta_expr("stop_reason")} or "") in '
                    f"{json.dumps(allowed, ensure_ascii=False)}"
                )
            )
        elif kind == "delivery_gate":
            status_allowed = params.get("status_in")
            if status_allowed is None and params.get("status") is not None:
                status_allowed = [params["status"]]
            tone_allowed = params.get("tone_in")
            status_list = [str(item) for item in (status_allowed or [])]
            tone_list = [str(item) for item in (tone_allowed or [])]
            conditions: list[str] = []
            if status_list:
                conditions.append(
                    f'str({_meta_expr("delivery_gate")} or "") in '
                    f"{json.dumps(status_list, ensure_ascii=False)}"
                )
            if tone_list:
                conditions.append(
                    f'str({_meta_expr("delivery_gate_tone")} or "") in '
                    f"{json.dumps(tone_list, ensure_ascii=False)}"
                )
            if not conditions:
                conditions.append(f'bool(str({_meta_expr("delivery_gate")} or ""))')
            asserts.append(_py(" and ".join(conditions)))
        elif kind == "claim_coverage_min":
            minimum = float(params.get("min", 0.0))
            coverage_expr = _meta_expr("claim_coverage")
            undeclared_expr = _meta_expr("claims_undeclared")
            asserts.append(
                _py(
                    f"({coverage_expr} is not None and not bool({undeclared_expr}) "
                    f"and float({coverage_expr}) >= {minimum!r})"
                )
            )
        elif kind == "anchor_valid":
            asserts.append(_py(f"int({_meta_expr('anchor_invalid')} or 0) == 0"))
    judge = case.get("judge")
    if isinstance(judge, dict) and judge.get("enabled", True) and judge.get("rubric_id"):
        asserts.append(
            {
                "type": "llm-rubric",
                "value": rubric_text(str(judge["rubric_id"])),
                "rubricPrompt": _rubric_prompt(),
            }
        )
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
    grader_rel = Path(
        os.path.relpath(repo_root / "scripts" / "promptfoo_judge_provider.py", out_dir)
    ).as_posix()
    tests: list[dict[str, Any]] = []
    for case in cases:
        if case.get("kind") == "metric":
            continue
        vars_payload = {
            "case_id": str(case.get("case_id") or ""),
            "kind": str(case.get("kind") or "agent"),
            "sentence": str(case.get("sentence") or ""),
            "fixture_root": str(case.get("fixture_root") or ""),
            "skill_roots": case.get("skill_roots") or [],
            "evidence": str(case.get("evidence") or ""),
            "turns": case.get("turns") or [],
            "assertions": case.get("assertions") or [],
            "model_id": model_id,
            "strict": True,
        }
        for key in ("auto_answer_seed", "max_auto_answer_rounds", "auto_escape_on_limit"):
            if key in case:
                vars_payload[key] = case[key]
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
                # 评审走项目自己的结构化 Judge：本地思考模型在 promptfoo 默认 grader 下
                # 常把 token 耗在 thinking 上，返回空正文导致 pass/score 解析失败。
                "provider": {
                    "id": f"file://{grader_rel}",
                    "label": f"devprompt-judge:{grader_model}",
                    "config": {"judge_model_id": grader_model},
                }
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
