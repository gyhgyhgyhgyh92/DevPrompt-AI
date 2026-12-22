"""promptfoo 的 llm-rubric 评审 provider：走项目自己的结构化 Judge（chat_structured）。

promptfoo 默认 openai grader 把 rubric+输出交给本地思考模型自由发挥，qwen3.5:4b 常把
token 全耗在 thinking 上，正文为空或 `"[...]"`，导致 pass/score 解析失败。
这里复用项目已验证的结构化输出路径（JSON Schema 注入 + pydantic 校验 + 一次纠偏），
返回 promptfoo 期望的 {pass, score, reason} JSON。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

_LOOP = asyncio.new_event_loop()


def _run(coro: Any) -> Any:
    return _LOOP.run_until_complete(coro)


def _resolve_judge_model(options: dict[str, Any], vars_payload: dict[str, Any]) -> str:
    config = options.get("config") if isinstance(options, dict) else None
    config_model = str(config.get("judge_model_id") or "") if isinstance(config, dict) else ""
    return str(
        vars_payload.get("judge_model_id")
        or config_model
        or os.environ.get("EVAL_JUDGE_MODEL_ID")
        or "m-qwen"
    )


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    from pydantic import BaseModel, Field

    from devprompt_ai.config import AppConfig
    from devprompt_ai.evals.arm_config import judge_cfg
    from devprompt_ai.harness.llm import chat_structured

    class Grade(BaseModel):
        passed: bool = Field(alias="pass")
        score: float = Field(ge=0, le=1)
        reason: str = Field(default="", max_length=300)

        model_config = {"populate_by_name": True}

    raw_vars = context.get("vars") if isinstance(context, dict) else {}
    vars_payload = raw_vars if isinstance(raw_vars, dict) else {}
    safe_options = options if isinstance(options, dict) else {}
    judge_model_id = _resolve_judge_model(safe_options, vars_payload)
    cfg, _info = judge_cfg(AppConfig(), judge_model_id=judge_model_id, arm_model_id="m-qwen")
    system = (
        "你是严格的离线评测裁判。只依据评分标准与待评输出判定，逐项核对标准中的必要条件；"
        "不得因为方案不是最优工程实践、风格或命名偏好就判 fail；不得推测真实执行效果。"
        "只输出符合 Schema 的 JSON 对象。"
    )
    try:
        grade = _run(
            chat_structured(
                cfg,
                Grade,
                system,
                prompt,
                timeout=float(os.environ.get("LLM_TIMEOUT") or 300),
                purpose="decide",
            )
        )
    except Exception as exc:  # noqa: BLE001 - 评审失败要如实暴露给 promptfoo
        reason = f"judge error: {type(exc).__name__}: {exc}"[:300]
        payload = json.dumps({"pass": False, "score": 0, "reason": reason}, ensure_ascii=False)
        return {"output": payload}
    return {
        "output": json.dumps(
            {"pass": grade.passed, "score": grade.score, "reason": grade.reason},
            ensure_ascii=False,
        )
    }
