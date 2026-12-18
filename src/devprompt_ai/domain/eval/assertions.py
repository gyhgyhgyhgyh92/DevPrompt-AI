"""规则断言求值（纯函数）：按 case 声明顺序逐条判定，返回脱敏明细。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from devprompt_ai.domain.eval.models import CaseOutcome


def _norm_path(value: str) -> str:
    return value.strip().replace("\\", "/").lstrip("./")


def _texts(params: Mapping[str, Any]) -> list[str]:
    raw = params.get("texts")
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw if str(item)]
    single = params.get("text")
    return [str(single)] if single else []


def _result(kind: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"type": kind, "pass": bool(passed), "detail": detail[:200]}


def evaluate_assertions(
    outcome: CaseOutcome, assertions: Sequence[Mapping[str, Any]] | None
) -> list[dict[str, Any]]:
    """求值断言列表；未知类型判失败并写明原因（不抛异常）。"""
    results: list[dict[str, Any]] = []
    for spec in assertions or ():
        if not isinstance(spec, Mapping):
            results.append(_result("invalid", False, "断言不是对象"))
            continue
        kind = str(spec.get("type") or "")
        raw_params = spec.get("params")
        params: Mapping[str, Any] = raw_params if isinstance(raw_params, Mapping) else spec
        try:
            results.append(_evaluate_one(outcome, kind, params))
        except (KeyError, TypeError, ValueError) as exc:
            results.append(_result(kind or "invalid", False, f"断言参数非法：{exc}"))
    return results


def _evaluate_one(outcome: CaseOutcome, kind: str, params: Mapping[str, Any]) -> dict[str, Any]:
    if kind == "target_path":
        expected = str(params.get("path") or "")
        actual = outcome.target_path
        ok = bool(expected) and _norm_path(actual) == _norm_path(expected)
        return _result(kind, ok, f"expected={_norm_path(expected)} actual={_norm_path(actual)}")
    if kind == "state":
        allowed = params.get("in")
        if allowed is None and params.get("equals") is not None:
            allowed = [params["equals"]]
        allowed_list = [str(item) for item in (allowed or [])]
        ok = bool(allowed_list) and outcome.state in allowed_list
        return _result(kind, ok, f"state={outcome.state} allowed={','.join(allowed_list)}")
    if kind == "delivery_gate":
        status_allowed = params.get("status_in")
        if status_allowed is None and params.get("status") is not None:
            status_allowed = [params["status"]]
        tone_allowed = params.get("tone_in")
        status_list = [str(item) for item in (status_allowed or [])]
        tone_list = [str(item) for item in (tone_allowed or [])]
        ok = True
        if status_list:
            ok = ok and outcome.delivery_gate_status in status_list
        if tone_list:
            ok = ok and outcome.delivery_gate_tone in tone_list
        if not status_list and not tone_list:
            ok = bool(outcome.delivery_gate_status)
        return _result(
            kind,
            ok,
            f"status={outcome.delivery_gate_status} tone={outcome.delivery_gate_tone}",
        )
    if kind in {"must_contain", "must_not_contain"}:
        texts = _texts(params)
        if not texts:
            return _result(kind, False, "空断言（未给出 texts）")
        field = str(params.get("in") or "all")
        if field == "body":
            haystack = outcome.body
        elif field == "reply_text":
            haystack = outcome.reply_text
        else:
            haystack = outcome.text_blob()
        if kind == "must_contain":
            missing = [text for text in texts if text not in haystack]
            return _result(kind, not missing, "missing=" + "|".join(missing) if missing else "ok")
        hit = [text for text in texts if text in haystack]
        return _result(kind, not hit, "hit=" + "|".join(hit) if hit else "ok")
    if kind == "claim_coverage_min":
        minimum = float(params.get("min", 0.0))
        coverage = outcome.claim_coverage
        ok = coverage is not None and not outcome.claims_undeclared and coverage >= minimum
        return _result(
            kind,
            ok,
            f"coverage={coverage} min={minimum} undeclared={outcome.claims_undeclared}",
        )
    if kind == "anchor_valid":
        return _result(kind, outcome.anchor_invalid == 0, f"invalid={outcome.anchor_invalid}")
    if kind == "stop_reason":
        allowed_raw = params.get("in") or params.get("equals") or []
        allowed = [
            str(item) for item in (allowed_raw if isinstance(allowed_raw, list) else [allowed_raw])
        ]
        allowed = [item for item in allowed if item]
        ok = bool(allowed) and outcome.stop_reason in allowed
        return _result(kind, ok, f"stop_reason={outcome.stop_reason} allowed={','.join(allowed)}")
    if kind == "clarify_count":
        maximum = int(params.get("max", 0))
        return _result(
            kind, outcome.clarify_count <= maximum, f"count={outcome.clarify_count} max={maximum}"
        )
    if kind == "max_latency_ms":
        maximum = int(params.get("max", 0))
        return _result(
            kind, outcome.latency_ms <= maximum, f"ms={outcome.latency_ms} max={maximum}"
        )
    if kind == "max_tokens":
        maximum = int(params.get("max", 0))
        return _result(kind, outcome.tokens <= maximum, f"tokens={outcome.tokens} max={maximum}")
    if kind == "multiturn_target_same":
        first, last = outcome.first_target_path, outcome.last_target_path
        ok = bool(first and last) and _norm_path(first) == _norm_path(last)
        return _result(kind, ok, f"first={_norm_path(first)} last={_norm_path(last)}")
    if kind == "anchor_reuse_min":
        minimum = float(params.get("min", 0.0))
        return _result(
            kind, outcome.anchor_reuse >= minimum, f"reuse={outcome.anchor_reuse} min={minimum}"
        )
    return _result(kind or "unknown", False, f"未知断言类型：{kind or '(空)'}")


def passed_all(results: Sequence[Mapping[str, Any]]) -> bool:
    return bool(results) and all(bool(item.get("pass")) for item in results)


def pass_score(results: Sequence[Mapping[str, Any]]) -> float:
    if not results:
        return 1.0
    passed = sum(1 for item in results if item.get("pass"))
    return round(passed / len(results), 4)
