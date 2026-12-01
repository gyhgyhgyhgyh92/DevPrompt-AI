"""记忆门禁与召回环防护的判定测试。"""

from __future__ import annotations

import pytest

from devprompt_ai.domain.memory.gates import (
    MAX_TEXT_CHARS,
    MIN_RECALL_COUNT,
    MIN_SCORE,
    MIN_UNIQUE_QUERIES,
    is_promotable,
    normalize_text,
    rejection_reason,
)
from devprompt_ai.domain.memory.ports import MemoryCandidate, Origin, SessionKind
from devprompt_ai.domain.memory.recall_guard import RecallGuard, fingerprint


def _candidate(**over: object) -> MemoryCandidate:
    base: dict[str, object] = {
        "text": "该项目统一使用 pnpm，不用 npm",
        "origin": Origin.OWNER,
        "session_kind": SessionKind.INTERACTIVE,
        "score": MIN_SCORE + 0.1,
        "recall_count": MIN_RECALL_COUNT + 1,
        "unique_queries": MIN_UNIQUE_QUERIES + 1,
    }
    base.update(over)
    return MemoryCandidate(**base)  # type: ignore[arg-type]


def test_eligible_candidate_passes() -> None:
    assert is_promotable(_candidate())
    assert rejection_reason(_candidate()) is None


@pytest.mark.parametrize(
    "over, expected",
    [
        ({"text": "   "}, "empty"),
        ({"text": "长" * (MAX_TEXT_CHARS + 1)}, "too_long"),
        ({"session_kind": SessionKind.CRON}, "session_kind:cron"),
        ({"session_kind": SessionKind.HEARTBEAT}, "session_kind:heartbeat"),
        ({"session_kind": SessionKind.SUBAGENT}, "session_kind:subagent"),
        ({"origin": Origin.UNTRUSTED}, "origin:untrusted"),
        ({"origin": Origin.SYSTEM}, "origin:system"),
        ({"score": MIN_SCORE - 0.01}, "low_score"),
        ({"recall_count": MIN_RECALL_COUNT - 1}, "rarely_recalled"),
        ({"unique_queries": MIN_UNIQUE_QUERIES - 1}, "low_query_diversity"),
    ],
)
def test_rejection_reasons(over: dict[str, object], expected: str) -> None:
    assert rejection_reason(_candidate(**over)) == expected


def test_thresholds_are_conjunctive() -> None:
    """三道阈值必须同时满足：任一项刚好卡线以下即被拒。"""
    assert not is_promotable(_candidate(score=MIN_SCORE - 0.001))
    assert not is_promotable(_candidate(recall_count=MIN_RECALL_COUNT - 1))
    assert not is_promotable(_candidate(unique_queries=MIN_UNIQUE_QUERIES - 1))
    assert is_promotable(
        _candidate(
            score=MIN_SCORE,
            recall_count=MIN_RECALL_COUNT,
            unique_queries=MIN_UNIQUE_QUERIES,
        )
    ), "卡线等于通过"


def test_untrusted_beats_other_qualifications() -> None:
    """来源不合格优先于分数：投毒内容分数再高也不晋升。"""
    poisoned = _candidate(origin=Origin.UNTRUSTED, score=0.99, recall_count=99)
    assert rejection_reason(poisoned) == "origin:untrusted"


def test_normalize_collapses_whitespace_and_case() -> None:
    assert normalize_text("  Use   PNPM\n\t") == "use pnpm"


def test_recall_guard_flags_echo() -> None:
    guard = RecallGuard()
    guard.remember_injected(["项目使用 pnpm"])
    assert guard.is_echo("项目使用   PNPM"), "归一化后应命中"
    assert not guard.is_echo("项目使用 npm")


def test_recall_guard_evicts_oldest() -> None:
    guard = RecallGuard(capacity=2)
    guard.remember_injected(["a", "b", "c"])
    assert len(guard) == 2
    assert not guard.is_echo("a"), "最早的已被淘汰"
    assert guard.is_echo("c")


def test_recall_guard_ignores_blank() -> None:
    guard = RecallGuard()
    guard.remember_injected(["", "   "])
    assert len(guard) == 0


def test_fingerprint_is_stable_across_whitespace() -> None:
    assert fingerprint("A  b") == fingerprint("a b")
