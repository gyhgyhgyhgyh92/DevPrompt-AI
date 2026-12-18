"""两次评测 run 的定量对比（纯函数）：配置 diff + 指标 delta + 逐 case 翻转。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from devprompt_ai.domain.eval.fingerprint import diff_config


def _results_map(run: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    results = run.get("results") or []
    out: dict[str, Mapping[str, Any]] = {}
    for item in results:
        if isinstance(item, Mapping) and item.get("case_id"):
            out[str(item["case_id"])] = item
    return out


def _metrics(results: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    items = list(results.values())
    n = len(items)
    passed = sum(1 for item in items if item.get("passed"))
    score_total = sum(float(item.get("score") or 0.0) for item in items)
    tokens = 0
    latency = 0
    for item in items:
        tokens_raw = item.get("tokens")
        if isinstance(tokens_raw, Mapping):
            tokens += int(tokens_raw.get("llm_tokens") or 0)
        elif isinstance(tokens_raw, (int, float)):
            tokens += int(tokens_raw)
        latency += int(item.get("latency_ms") or 0)
    return {
        "cases": n,
        "passed": passed,
        "pass_rate": round(passed / n, 4) if n else 0.0,
        "avg_score": round(score_total / n, 4) if n else 0.0,
        "total_tokens": tokens,
        "avg_latency_ms": round(latency / n, 1) if n else 0.0,
    }


def _delta(left: float, right: float) -> dict[str, float]:
    return {"left": left, "right": right, "delta": round(right - left, 4)}


def compare_runs(left_run: Mapping[str, Any], right_run: Mapping[str, Any]) -> dict[str, Any]:
    """``left_run``/``right_run``：``{run_id, config, results:[{case_id,passed,score,...}]}``。"""
    left_results = _results_map(left_run)
    right_results = _results_map(right_run)
    lm, rm = _metrics(left_results), _metrics(right_results)
    cases: list[dict[str, Any]] = []
    summary = {"improved": 0, "regressed": 0, "same": 0, "only_left": 0, "only_right": 0}
    for case_id in sorted(set(left_results) | set(right_results)):
        l_item, r_item = left_results.get(case_id), right_results.get(case_id)
        l_pass = bool(l_item.get("passed")) if l_item is not None else None
        r_pass = bool(r_item.get("passed")) if r_item is not None else None
        if l_pass is None:
            change = "only_right"
        elif r_pass is None:
            change = "only_left"
        elif l_pass == r_pass:
            change = "same"
        elif r_pass:
            change = "improved"
        else:
            change = "regressed"
        summary[change] += 1
        cases.append(
            {
                "case_id": case_id,
                "left_passed": l_pass,
                "right_passed": r_pass,
                "change": change,
                "left_score": None if l_item is None else float(l_item.get("score") or 0.0),
                "right_score": None if r_item is None else float(r_item.get("score") or 0.0),
            }
        )
    return {
        "config_diff": diff_config(left_run.get("config") or {}, right_run.get("config") or {}),
        "metrics": {
            "pass_rate": _delta(lm["pass_rate"], rm["pass_rate"]),
            "avg_score": _delta(lm["avg_score"], rm["avg_score"]),
            "total_tokens": _delta(float(lm["total_tokens"]), float(rm["total_tokens"])),
            "avg_latency_ms": _delta(lm["avg_latency_ms"], rm["avg_latency_ms"]),
        },
        "cases": cases,
        "summary": summary,
    }
