"""promptfoo 自定义 Python provider（dev-only）：走与自建评测相同的 EvalReplayEnv（仅本地模型）。

由 ``eval/promptfoo/promptfooconfig.yaml`` 以 ``file://../scripts/promptfoo_provider.py`` 引用。
``call_api`` 从 promptfoo 传入的 ``context["vars"]`` 读取 case 信息与 model_id；
模型端点必须是模型注册表里登记的回环地址，否则 7009 拒绝。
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

# promptfoo 的 Python provider 是常驻 worker：每次调用都 asyncio.run 会关掉事件循环，
# 复用其中的 httpx/agents 连接池，下一例就报「Event loop is closed」而 ABORTED。
# 这里用进程级长生命周期事件循环，所有用例共享同一循环。
_LOOP = asyncio.new_event_loop()


def _run(coro: Any) -> Any:
    return _LOOP.run_until_complete(coro)


def _claim_anchor_metadata(container: dict[str, Any]) -> dict[str, Any]:
    claim_report = container.get("claim_report")
    anchor_report = container.get("anchor_report")
    claims = claim_report if isinstance(claim_report, dict) else {}
    anchors = anchor_report if isinstance(anchor_report, dict) else {}
    invalid = anchors.get("invalid")
    coverage = claims.get("coverage")
    return {
        "claim_coverage": coverage if isinstance(coverage, (int, float)) else None,
        "claims_undeclared": bool(claims.get("undeclared", False)),
        "anchor_invalid": len(invalid) if isinstance(invalid, list) else 0,
    }


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    from devprompt_ai.config import AppConfig
    from devprompt_ai.evals.replay_env import EvalReplayEnv

    raw_vars = context.get("vars") if isinstance(context, dict) else {}
    vars_payload: dict[str, Any] = raw_vars if isinstance(raw_vars, dict) else {}
    model_id = str(vars_payload.get("model_id") or os.environ.get("EVAL_MODEL_ID") or "")
    case = {
        "case_id": str(vars_payload.get("case_id") or "pf-case"),
        "kind": str(vars_payload.get("kind") or "agent"),
        "sentence": str(vars_payload.get("sentence") or prompt or ""),
        "fixture_root": str(vars_payload.get("fixture_root") or ""),
        "skill_roots": vars_payload.get("skill_roots") or [],
        "evidence": str(vars_payload.get("evidence") or ""),
    }
    for key in ("turns", "assertions", "auto_answer_seed", "auto_escape_on_limit"):
        if key in vars_payload:
            case[key] = vars_payload[key]
    if "max_auto_answer_rounds" in vars_payload:
        case["max_auto_answer_rounds"] = vars_payload["max_auto_answer_rounds"]
    strict = bool(vars_payload.get("strict", True))
    cache_file = os.environ.get("PROMPTFOO_CACHE_FILE", "").strip()
    if cache_file:
        try:
            cache = json.loads(Path(cache_file).read_text(encoding="utf-8"))
        except Exception:
            cache = {}
        cached = cache.get(str(case.get("case_id") or ""))
        if isinstance(cached, dict):
            gate = cached.get("delivery_gate") or {}
            gate_dict = gate if isinstance(gate, dict) else {}
            return {
                "output": str(cached.get("body") or cached.get("reply_text") or ""),
                "metadata": {
                    "state": str(cached.get("state") or "DONE"),
                    "target_path": str((cached.get("target") or {}).get("path") or ""),
                    "stop_reason": str(cached.get("stop_reason") or ""),
                    "auto_escaped": bool(cached.get("auto_escaped")),
                    "auto_answer_rounds": int(cached.get("auto_answer_rounds") or 0),
                    "delivery_gate": gate_dict.get("status") if gate_dict else "",
                    "delivery_gate_tone": gate_dict.get("tone") if gate_dict else "",
                    **_claim_anchor_metadata(cached),
                },
            }
    outcome, payload, _turns, _digest = _run(
        EvalReplayEnv().run_case(
            AppConfig(), case, repo_root=ROOT, model_id=model_id, strict=strict
        )
    )
    text = str(payload.get("body") or payload.get("reply_text") or "")
    gate = payload.get("delivery_gate") or {}
    gate_dict = gate if isinstance(gate, dict) else {}
    return {
        "output": text,
        "metadata": {
            "state": outcome.state,
            "target_path": outcome.target_path,
            "stop_reason": outcome.stop_reason,
            "auto_escaped": bool(payload.get("auto_escaped")),
            "auto_answer_rounds": int(payload.get("auto_answer_rounds") or 0),
            "delivery_gate": gate_dict.get("status") if gate_dict else "",
            "delivery_gate_tone": gate_dict.get("tone") if gate_dict else "",
            **_claim_anchor_metadata(payload),
        },
    }
