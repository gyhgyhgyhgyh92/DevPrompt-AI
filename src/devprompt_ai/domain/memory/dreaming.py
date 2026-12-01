"""Dreaming 三阶段（2026-11-30）：把日常层记忆熬成长期层（curated）。

- **light**：按归一化文本分桶去重，统计出现次数与会话数；
- **rem**：对分桶结果做一次 ``areflect`` 主题归纳；
- **deep**：过 ``gates`` 的桶写入 curated；归纳文本只在有桶通过时一并写入，
  避免「凭空生成的总结」污染长期层。

失败回落：``areflect`` 失败或返回空串时，deep 仍按 append-only 写入通过门禁的桶，
归纳这一步只是增强，不是前置条件。

``recall_count`` / ``unique_queries`` 用「出现次数 / 不同会话数」近似——当前没有
持久化召回统计，这是可接受的最小实现。
``shortcut: 用会话数近似问法多样性, 接入真实召回统计后替换``
"""

from __future__ import annotations

import contextlib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Final

from devprompt_ai.domain.memory.gates import normalize_text, rejection_reason
from devprompt_ai.domain.memory.ports import MemoryCandidate, MemoryPort, Origin, SessionKind

#: 单次 dreaming 最多处理的桶数：防止一次会话把整个历史都翻出来。
MAX_BUCKETS: Final = 20
#: 归纳文本的类别标签。
CURATED_TAG: Final = "curated"


@dataclass(frozen=True, slots=True)
class DreamReport:
    """一次 dreaming 的结果（只含计数，不含正文，可直接进日志）。"""

    buckets: int = 0
    promoted: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    reflected: bool = False


def bucket_candidates(
    texts: Iterable[str],
    *,
    origin: Origin,
    session_kind: SessionKind,
    session_ids: Sequence[str] = (),
) -> list[MemoryCandidate]:
    """light：归一化去重 + 计数 → 候选列表（按出现次数降序）。"""
    counts: dict[str, int] = defaultdict(int)
    originals: dict[str, str] = {}
    for text in texts:
        cleaned = " ".join(text.split()).strip()
        if not cleaned:
            continue
        key = normalize_text(cleaned)
        counts[key] += 1
        originals.setdefault(key, cleaned)

    unique_sessions = len({item for item in session_ids if item}) or 1
    ordered = sorted(counts.items(), key=lambda pair: pair[1], reverse=True)[:MAX_BUCKETS]
    candidates: list[MemoryCandidate] = []
    for key, count in ordered:
        candidates.append(
            MemoryCandidate(
                text=originals[key],
                origin=origin,
                session_kind=session_kind,
                score=min(1.0, count / 3),
                recall_count=count,
                unique_queries=min(count, unique_sessions),
            )
        )
    return candidates


class DreamingEngine:
    """按「分桶 → 归纳 → 门禁」顺序推进；所有存储失败只降级，不抛给调用方。"""

    def __init__(self, memory: MemoryPort) -> None:
        self._memory = memory

    async def run(
        self,
        bank: str,
        texts: Iterable[str],
        *,
        origin: Origin = Origin.AGENT,
        session_kind: SessionKind = SessionKind.INTERACTIVE,
        session_ids: Sequence[str] = (),
    ) -> DreamReport:
        candidates = bucket_candidates(
            texts, origin=origin, session_kind=session_kind, session_ids=session_ids
        )
        if not candidates:
            return DreamReport()

        skipped: dict[str, int] = defaultdict(int)
        promotable: list[MemoryCandidate] = []
        for candidate in candidates:
            reason = rejection_reason(candidate)
            if reason is None:
                promotable.append(candidate)
            else:
                skipped[reason] += 1

        reflected = False
        remembered_texts: set[str] = set()
        if promotable:
            insight = ""
            # 归纳失败回落 append-only，不阻断晋升
            with contextlib.suppress(Exception):
                insight = await self._memory.areflect(
                    bank, "归纳这些反复出现的项目事实：\n" + "\n".join(c.text for c in promotable)
                )
            reflected = bool(insight.strip())
            for candidate in promotable:
                if await self._memory.aretain(bank, candidate, tags=(CURATED_TAG,)):
                    remembered_texts.add(normalize_text(candidate.text))
            if insight.strip():
                best = promotable[0]
                insight_candidate = MemoryCandidate(
                    text=insight.strip()[:400],
                    origin=origin,
                    session_kind=session_kind,
                    score=best.score,
                    recall_count=best.recall_count,
                    unique_queries=best.unique_queries,
                    tags=(CURATED_TAG, "dream:insight"),
                )
                await self._memory.aretain(bank, insight_candidate, tags=(CURATED_TAG,))

        return DreamReport(
            buckets=len(candidates),
            promoted=len(remembered_texts),
            skipped=dict(skipped),
            reflected=reflected,
        )
