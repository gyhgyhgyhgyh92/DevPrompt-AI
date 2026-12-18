"""promptfoo 自定义 Python provider（dev-only）：走与自建评测相同的 EvalReplayEnv（仅本地模型）。

由 ``eval/promptfoo/promptfooconfig.yaml`` 以 ``file://../scripts/promptfoo_provider.py`` 引用。
``call_api`` 从 promptfoo 传入的 ``context["vars"]`` 读取 case 信息与 model_id；
模型端点必须是模型注册表里登记的回环地址，否则 7009 拒绝。
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    from devprompt_ai.config import AppConfig
    from devprompt_ai.evals.replay_env import EvalReplayEnv

    raw_vars = context.get("vars") if isinstance(context, dict) else {}
    vars_payload: dict[str, Any] = raw_vars if isinstance(raw_vars, dict) else {}
    model_id = str(vars_payload.get("model_id") or os.environ.get("EVAL_MODEL_ID") or "")
    case = {
        "case_id": str(vars_payload.get("case_id") or "pf-case"),
        "kind": "agent",
        "sentence": str(vars_payload.get("sentence") or prompt or ""),
        "fixture_root": str(vars_payload.get("fixture_root") or ""),
        "skill_roots": vars_payload.get("skill_roots") or [],
        "evidence": str(vars_payload.get("evidence") or ""),
    }
    strict = bool(vars_payload.get("strict", True))
    outcome, payload, _turns, _digest = asyncio.run(
        EvalReplayEnv().run_case(
            AppConfig(), case, repo_root=ROOT, model_id=model_id, strict=strict
        )
    )
    text = str(payload.get("body") or payload.get("reply_text") or "")
    return {
        "output": text,
        "metadata": {
            "state": outcome.state,
            "target_path": outcome.target_path,
            "stop_reason": outcome.stop_reason,
        },
    }
