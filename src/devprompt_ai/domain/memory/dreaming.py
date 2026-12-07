"""Dreaming 三阶段（2026-11-30）：把日常层记忆熬成长期层（curated）。

- **light**：按归一化文本分桶去重，统计出现次数与会话数；
- **rem**：主题归纳。2026-12-06 起 **不再落库**——归纳是模型自述，会绕过门禁
  直进长期层，实测晋升出来的多是「记忆中没有 XX 记录」这类自指内容；
- **deep**：过 ``gates`` 的桶写入 curated。

``recall_count`` / ``unique_queries`` 优先取 ``memory_recall`` 的真实注入统计（调用方
经 ``stats`` 传入）；未提供时才退回「出现次数 / 不同会话数」——后者对自由文本几乎
不成立，仅作为无统计源时的降级。
"""

from __future__ import annotations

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
    stats: dict[str, tuple[int, int]] | None = None,
) -> list[MemoryCandidate]:
    """light：归一化去重 + 计数 → 候选列表（按出现次数降序）。

    ``stats`` 是「文本 → (召回次数, 不同问法数)」的真实注入统计。给了就按它判，
    没给才退回「文本出现次数 / 会话数」的旧近似——后者对自由文本几乎不成立。
    """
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
        recall_count, unique_queries = count, min(count, unique_sessions)
        if stats is not None:
            # 有真实统计时以它为准：没被召回过就是 0，不再拿「写了多少遍」凑数
            recall_count, unique_queries = stats.get(key, (0, 0))
        candidates.append(
            MemoryCandidate(
                text=originals[key],
                origin=origin,
                session_kind=session_kind,
                score=min(1.0, recall_count / 3),
                recall_count=recall_count,
                unique_queries=unique_queries,
            )
        )
    return candidates


class DreamingEngine:
    """按「分桶 → 门禁 → 写入」推进；所有存储失败只降级，不抛给调用方。"""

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
        stats: dict[str, tuple[int, int]] | None = None,
    ) -> DreamReport:
        candidates = bucket_candidates(
            texts,
            origin=origin,
            session_kind=session_kind,
            session_ids=session_ids,
            stats=stats,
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

        remembered_texts: set[str] = set()
        if promotable:
            for candidate in promotable:
                if await self._memory.aretain(bank, candidate, tags=(CURATED_TAG,)):
                    remembered_texts.add(normalize_text(candidate.text))

        return DreamReport(
            buckets=len(candidates),
            promoted=len(remembered_texts),
            skipped=dict(skipped),
            # 不再写入 areflect 归纳（2026-12-06）：它是模型自述，绕过门禁直进长期层，
            # 实测晋升出来的多是「记忆中没有 XX 记录」这类自指内容，反而污染召回。
            reflected=False,
        )
