"""本地模型 arm 解析：复用模型注册表 + 强制回环端点 + 关闭多模型主备链。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from devprompt_ai.config import AppConfig
from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.domain.eval.local import is_local_endpoint


def find_entry(model_id: str) -> dict[str, Any]:
    wanted = (model_id or "").strip()
    if not wanted:
        raise DevPromptError(
            "必须指定本地模型 model_id（评测仅走本地模型注册表条目）", code=7010, context={}
        )
    from devprompt_ai.memory.settings_store import read_model_registry

    registry = read_model_registry()
    for entry in registry.get("models") or []:
        if isinstance(entry, dict) and wanted in {
            str(entry.get("id") or ""),
            str(entry.get("model_id") or ""),
        }:
            return entry
    raise DevPromptError(f"模型条目不存在：{wanted}", code=7010, context={"model_id": wanted})


def require_local_entry(entry: dict[str, Any]) -> str:
    base_url = str(entry.get("base_url") or "")
    if not is_local_endpoint(base_url):
        raise DevPromptError(
            "评测仅允许本地回环模型端点（如 http://127.0.0.1:11434/v1）",
            code=7009,
            context={"model_id": str(entry.get("model_id") or ""), "base_url": base_url},
        )
    return base_url


def _apply_params(cfg: AppConfig, params: dict[str, Any] | None) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    merged = dict(cfg.llm_params or {})
    for key, value in (params or {}).items():
        if value is None:
            continue
        if key == "temperature":
            updates["llm_temperature"] = float(value)
        elif key == "max_tokens":
            updates["llm_max_tokens"] = int(value)
        elif key == "api_mode":
            updates["api_mode"] = str(value)
        else:
            merged[str(key)] = value
    updates["llm_params"] = merged
    return updates


def arm_cfg(
    base_cfg: AppConfig,
    model_id: str,
    *,
    params: dict[str, Any] | None = None,
    skill_roots: Sequence[str] | None = None,
) -> tuple[AppConfig, dict[str, Any]]:
    """按注册表条目生成本地单模型评测配置，并关闭一切非本地/副作用开关。"""
    entry = find_entry(model_id)
    require_local_entry(entry)
    from devprompt_ai.harness.llm import _candidate_cfg

    cfg = _candidate_cfg(base_cfg, entry)
    updates: dict[str, Any] = {
        "multi_model_routing": False,
        "rag_enabled": False,
        "memory_enabled": False,
        "obs_trace_enabled": False,
        "obs_metrics_enabled": False,
        "obs_replay_enabled": False,
        "telemetry": False,
        "task_first_code_enabled": True,
        "skills_dirs": ",".join(str(root) for root in (skill_roots or ())),
    }
    updates.update(_apply_params(cfg, params))
    merged = dict(updates.get("llm_params") or {})
    if "seed" not in merged:
        merged["seed"] = 42
    updates["llm_params"] = merged
    # 不强制 temperature=0：本地 qwen3.5 思考模型在贪心解码下易陷入长思考并耗尽输出预算
    # （finish_reason=length 无正文）；固定 seed 已能锁定采样，显式 params 仍可覆盖温度。
    out = cfg.model_copy(update=updates)
    if not is_local_endpoint(out.llm_base_url):
        raise DevPromptError(
            "评测仅允许本地回环模型端点", code=7009, context={"base_url": out.llm_base_url}
        )
    info = {
        "model_id": out.llm_model,
        "provider": out.llm_provider,
        "base_url": out.llm_base_url,
        "api_mode": out.api_mode,
        "params": {
            "temperature": out.llm_temperature,
            "max_tokens": out.llm_max_tokens,
            "llm_params": out.llm_params,
        },
    }
    return out, info


def judge_cfg(
    base_cfg: AppConfig,
    *,
    judge_model_id: str,
    arm_model_id: str,
    params: dict[str, Any] | None = None,
) -> tuple[AppConfig, dict[str, Any]]:
    """Judge 配置：可独立指定本地模型，缺省与被测模型相同；不注入技能。"""
    chosen = (judge_model_id or "").strip() or arm_model_id
    return arm_cfg(base_cfg, chosen, params=params, skill_roots=[])
