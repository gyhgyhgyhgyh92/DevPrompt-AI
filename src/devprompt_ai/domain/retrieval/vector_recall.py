"""向量召回合并与历史示例渲染（纯函数，零 I/O）。

向量命中在语义上仍是「候选符号」：先还原成 ``Candidate``，再和词法候选按
(name, path) 去重，最后交给现有 ``reorder_by_lexicon`` 做三路 RRF。这样不会另造
一套打分口径，也不改变候选池的类型约束。
"""

from __future__ import annotations

from collections.abc import Sequence

from devprompt_ai.domain.models import Candidate, VectorHit
from devprompt_ai.domain.retrieval.candidates import MAX_CANDIDATES

#: 历史示例注入的字符预算。
HISTORY_EXAMPLE_CHARS: int = 1200


def _candidate_from_hit(hit: VectorHit) -> Candidate | None:
    meta = hit.meta
    name = str(meta.get("name", "")).strip()
    path = str(meta.get("path", "")).strip()
    if not name or not path:
        return None
    try:
        line = int(meta.get("line", 0) or 0)
    except (TypeError, ValueError):
        line = 0
    return Candidate(
        name=name,
        path=path,
        line=line,
        score=float(hit.score),
        source="vector",
        signature=str(meta.get("signature", "")).strip(),
    )


def merge_vector_candidates(
    candidates: Sequence[Candidate],
    hits: Sequence[VectorHit],
    *,
    max_candidates: int = MAX_CANDIDATES,
) -> tuple[list[Candidate], list[int], int]:
    """把向量命中并入候选池。

    :returns: (合并后的候选, 向量名次对应的候选下标, 新增条数)
    """
    merged = list(candidates)
    index_by_key = {(item.name, item.path): index for index, item in enumerate(merged)}
    vector_rank: list[int] = []
    added = 0
    for hit in hits:
        candidate = _candidate_from_hit(hit)
        if candidate is None:
            continue
        key = (candidate.name, candidate.path)
        index = index_by_key.get(key)
        if index is None:
            if len(merged) >= max_candidates * 2:
                continue
            index = len(merged)
            merged.append(candidate)
            index_by_key[key] = index
            added += 1
        if index not in vector_rank:
            vector_rank.append(index)
    return merged, vector_rank, added


def render_history_examples(
    hits: Sequence[VectorHit], *, limit_chars: int = HISTORY_EXAMPLE_CHARS
) -> str:
    """把历史召回渲染成 few-shot 块；超预算时按顺序截断，不静默拼接。"""
    blocks: list[str] = []
    used = 0
    for index, hit in enumerate(hits, start=1):
        meta = hit.meta
        title = str(meta.get("title", "")).strip()
        body = str(meta.get("body_excerpt", "")).strip()
        sentence = str(meta.get("sentence", "")).strip()
        if not sentence:
            sentence = hit.text.splitlines()[0].strip() if hit.text else ""
        try:
            turn = int(meta.get("turn_index", 0) or 0) + 1
        except (TypeError, ValueError):
            turn = 0
        block = f"[历史相似方案 {index}｜第{turn}轮] 需求：{sentence}"
        if title:
            block += f"\n方案：{title}"
        if body:
            block += f"\n{body}"
        cost = len(block) + (2 if blocks else 0)
        if used + cost > limit_chars:
            break
        blocks.append(block)
        used += cost
    return "\n\n".join(blocks)
