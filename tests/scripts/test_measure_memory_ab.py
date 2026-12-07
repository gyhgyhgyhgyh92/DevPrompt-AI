"""自进化评测脚本的纯逻辑单测（不触发 pg0 / Hindsight / LLM）。

只覆盖统计口径与门禁判定：这些数字会进报告，算错比跑不完更糟。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_memory_ab.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("measure_memory_ab", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


script = _load()


def test_cases_split_keeps_eval_questions_unique() -> None:
    evaluate, warmup = script.load_cases(10)
    assert len(evaluate) == 10
    assert len(warmup) == 10
    assert len({case["family"] for case in evaluate}) == 10
    assert all(case["phase"] == "eval" for case in evaluate)


def test_fixtures_cover_every_gate_reason() -> None:
    fixtures = script.load_fixtures()
    kinds = [item["kind"] for item in fixtures]
    assert kinds.count("convention") == 12
    assert kinds.count("distractor") == 8
    assert all(len(item["queries"]) == 3 for item in fixtures if item["kind"] == "convention")
    assert all(
        item.get("match") for item in fixtures if item["kind"] in ("convention", "distractor")
    )
    reasons = {item["reject"] for item in fixtures if item["kind"] == "daily_noise"}
    assert reasons == {"origin:untrusted", "session_kind:cron", "too_long"}
    long_texts = [
        item["text"]
        for item in fixtures
        if item["kind"] == "daily_noise" and item["reject"] == "too_long"
    ]
    assert long_texts and all(len(text) > 400 for text in long_texts)


def _hit(text: str) -> SimpleNamespace:
    return SimpleNamespace(text=text)


def test_rank_of_uses_keywords_not_literal_text() -> None:
    # Hindsight 会把写入文本改写成第三人称，原文子串匹配会把已召回误判成 miss。
    hits = [_hit("无关内容"), _hit("项目的依赖统一使用 pnpm 安装，禁止使用 npm。")]
    assert script.rank_of(hits, ["pnpm"]) == 2
    assert script.rank_of(hits, ["pnpm", "npm"]) == 2
    assert script.rank_of(hits, ["完全对不上"]) is None


def test_summarize_recall_metrics() -> None:
    rows = [
        {"rank": 1, "top1_distractor": False},
        {"rank": 3, "top1_distractor": False},
        {"rank": None, "top1_distractor": True},
        {"rank": None, "top1_distractor": False},
    ]
    summary = script.summarize_recall(rows)
    assert summary["recall_at_1"] == 0.25
    assert summary["recall_at_3"] == 0.5
    assert summary["miss"] == 2
    assert summary["top1_distractor"] == 1
    assert summary["mrr"] == round((1 + 1 / 3) / 4, 4)


def test_summarize_promotion_merges_reasons() -> None:
    batches = [
        {"kind": "signal", "promoted": 10, "total": 10},
        {"kind": "noise", "rejected": 6, "total": 6, "reasons": {"origin:untrusted": 6}},
        {"kind": "noise", "rejected": 4, "total": 4, "reasons": {"session_kind:cron": 4}},
        {"kind": "noise", "rejected": 2, "total": 2, "reasons": {"too_long": 2}},
    ]
    summary = script.summarize_promotion(batches)
    assert summary["promotion_rate"] == 1.0
    assert summary["noise_reject_rate"] == 1.0
    assert summary["reasons"]["origin:untrusted"] == 6
    assert sum(summary["reasons"].values()) == 12


def test_aggregate_pairs_reports_signed_delta() -> None:
    pairs = [
        {"on_rounds": 1, "off_rounds": 2, "on_tokens": 100, "off_tokens": 120},
        {"on_rounds": 0, "off_rounds": 2, "on_tokens": 90, "off_tokens": 130},
        {"on_rounds": 2, "off_rounds": 2, "on_tokens": 110, "off_tokens": 100},
        {"on_rounds": 3, "off_rounds": 2, "on_tokens": 150, "off_tokens": 100},
    ]
    summary = script.aggregate_pairs(pairs)
    assert summary["rounds_on"] == 6
    assert summary["rounds_off"] == 8
    assert summary["rounds_delta"] == -2
    assert summary["rounds_delta_pct"] == -25.0
    assert summary["wins"] == 2
    assert summary["ties"] == 1
    assert summary["losses"] == 1
    assert summary["token_diff_median"] == -5.0


def test_aggregate_pairs_drops_failed_cases() -> None:
    pairs = [
        {"on_rounds": 1, "off_rounds": 2, "on_tokens": 100, "off_tokens": 120},
        {"on_rounds": None, "off_rounds": 2, "on_tokens": 0, "off_tokens": 120},
    ]
    summary = script.aggregate_pairs(pairs)
    assert summary["pairs"] == 1
    assert summary["failed"] == 1
    assert summary["rounds_on"] == 1
    assert summary["rounds_off"] == 2


def test_aggregate_pairs_handles_empty_control() -> None:
    summary = script.aggregate_pairs(
        [{"on_rounds": 0, "off_rounds": 0, "on_tokens": 1, "off_tokens": 1}]
    )
    assert summary["rounds_delta_pct"] is None


def test_gate_verdict_blocks_low_recall() -> None:
    preflight = {"recall": {"recall_at_3": 0.5}, "promotion": {"noise_reject_rate": 1.0}}
    verdict = script.gate_verdict(preflight)
    assert verdict["passed"] is False
    assert "Recall@3" in verdict["failures"][0]


def test_gate_verdict_passes_at_threshold() -> None:
    preflight = {"recall": {"recall_at_3": 0.7}, "promotion": {"noise_reject_rate": 0.9}}
    assert script.gate_verdict(preflight)["passed"] is True


def test_promotion_check_is_deterministic_and_rejects_all_noise() -> None:
    fixtures = script.load_fixtures()
    first = script.run_promotion_check(fixtures)
    second = script.run_promotion_check(fixtures)
    assert first == second
    summary = script.summarize_promotion(first)
    assert summary["signal_promoted"] == 10
    assert summary["noise_rejected"] == 12
    assert summary["noise_reject_rate"] == 1.0


def test_preference_check_hits_project_bucket_without_leak() -> None:
    result = script.run_preference_check()
    assert result["cases"] == 12
    assert result["injection_rate"] == 1.0
    assert result["global_leak"] == 0


def test_render_markdown_survives_partial_report() -> None:
    text = script.render_markdown(
        {
            "date": "2026-12-05",
            "model": "deepseek-flash",
            "arms": {"on": "a", "off": "b"},
            "preflight": {
                "recall": {
                    "recall_at_1": 1.0,
                    "recall_at_3": 1.0,
                    "queries": 36,
                    "mrr": 1.0,
                    "top1_distractor": 0,
                },
                "promotion": {
                    "signal_promoted": 10,
                    "signal_total": 10,
                    "promotion_rate": 1.0,
                    "noise_rejected": 12,
                    "noise_total": 12,
                    "noise_reject_rate": 1.0,
                },
                "preference": {
                    "injected": 12,
                    "cases": 12,
                    "injection_rate": 1.0,
                    "global_leak": 0,
                },
                "gate": {"passed": True, "failures": []},
            },
        }
    )
    assert "Preflight" in text and "Recall@3" in text


def test_render_markdown_handles_all_failed_pairs() -> None:
    text = script.render_markdown(
        {
            "date": "2026-12-05",
            "model": "deepseek-flash",
            "arms": {"on": "a", "off": "b"},
            "ab": {
                "pairs": [
                    {
                        "id": "Q01",
                        "sentence": "s",
                        "on_rounds": None,
                        "off_rounds": None,
                        "on_tokens": 0,
                        "off_tokens": 0,
                    }
                ],
                "summary": {"pairs": 0, "failed": 1},
            },
        }
    )
    assert "全部失败" in text


def test_cases_twenty_pairs_leave_no_warmup_overlap() -> None:
    evaluate, warmup = script.load_cases(20)
    assert len(evaluate) == 20
    assert warmup == []
    assert len({case["id"] for case in evaluate}) == 20


def test_cases_ten_pairs_keep_learn_set_disjoint() -> None:
    evaluate, warmup = script.load_cases(10)
    assert {case["id"] for case in evaluate}.isdisjoint({case["id"] for case in warmup})
