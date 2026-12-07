"""符号卡向量索引（2026-12 RAG）。

只嵌「符号卡」而不是代码正文：name + 子词 + signature + path + kind 足以把
「中文需求 → 英文标识符」的召回缺口补上，且能 1:1 映射回现有 Candidate。
索引是增量且旁路：失败保留旧索引，下次检索重试。
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from devprompt_ai.common.text import split_identifier
from devprompt_ai.domain.models import Symbol
from devprompt_ai.harness.embeddings import EmbeddingClient, vector_literal
from devprompt_ai.memory.pg.vector_store import PgVectorStore

logger = logging.getLogger(__name__)

#: 单次嵌入/写入的卡片数；内部再按 embedding_batch_size 切批。
INDEX_BATCH: int = 256
#: 超限时优先保留的符号类型（函数/类优先，变量其次）。
_KIND_PRIORITY: dict[str, int] = {"function": 0, "class": 1, "variable": 2, "other": 3}


@dataclass(frozen=True, slots=True)
class IndexReport:
    """一次索引的计数（只进日志，不进 prompt）。"""

    total: int = 0
    embedded: int = 0
    deleted: int = 0
    failed: bool = False


def build_symbol_card(symbol: Symbol, siblings: Sequence[str] = ()) -> str:
    """符号卡的检索文本：路径在前，再名称/子词、签名与同文件符号名。

    子词切分让 getUserById 也能被 get/user/by/id 命中；路径前置与同文件符号名
    一起把「中文行为描述 → 文件内某个函数」的语义带进卡里（2026-12 实测
    pinia 由 19/20 提升到 20/20）。
    """
    words = " ".join(split_identifier(symbol.name))
    parts = [f"{symbol.path} | {symbol.name} {words}".strip(), symbol.signature, symbol.kind]
    if siblings:
        parts.append("siblings: " + ", ".join(list(siblings)[:60]))
    return " | ".join(parts).strip()[:3000]


def symbol_key(symbol: Symbol) -> str:
    """稳定键；行号变化会产生新键，旧键由 delete_missing 清掉。"""
    return f"{symbol.path}#{symbol.name}#{symbol.kind}#{symbol.line}"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cap(symbols: Sequence[Symbol], max_symbols: int) -> list[Symbol]:
    if len(symbols) <= max_symbols:
        return list(symbols)
    ordered = sorted(
        symbols,
        key=lambda item: (_KIND_PRIORITY.get(item.kind, 3), item.path, item.line),
    )
    return ordered[:max_symbols]


class SymbolIndexer:
    """把符号表写成 ``vector_entries(namespace='code')`` 的后台索引器。"""

    def __init__(
        self,
        store: PgVectorStore,
        embedder: EmbeddingClient,
        *,
        max_symbols: int = 30000,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._max_symbols = max(1, int(max_symbols))

    async def ensure(self, project_root: str, symbols: Sequence[Symbol]) -> IndexReport:
        if not project_root.strip() or not symbols or not self._embedder.available:
            return IndexReport()

        cards: dict[str, tuple[Symbol, str, str]] = {}
        capped = _cap(symbols, self._max_symbols)
        by_path: dict[str, list[str]] = defaultdict(list)
        for symbol in capped:
            by_path[symbol.path].append(symbol.name)
        for symbol in capped:
            card = build_symbol_card(symbol, by_path[symbol.path])
            if card:
                cards[symbol_key(symbol)] = (symbol, card, _digest(card))
        if not cards:
            return IndexReport()

        try:
            existing = await self._store.load_hashes("code", project_root)
        except Exception:  # noqa: BLE001 - 向量表不可用时旁路
            logger.warning("rag.index_hash_failed", exc_info=True)
            return IndexReport(total=len(cards), failed=True)

        changed = [
            (key, symbol, card, digest)
            for key, (symbol, card, digest) in cards.items()
            if existing.get(key) != digest
        ]
        embedded = 0
        for start in range(0, len(changed), INDEX_BATCH):
            chunk = changed[start : start + INDEX_BATCH]
            vectors = await self._embedder.embed_texts([card for _, _, card, _ in chunk])
            if vectors is None:
                logger.warning("rag.index_embed_failed", extra={"project": project_root})
                return IndexReport(total=len(cards), embedded=embedded, failed=True)
            rows = []
            for (key, symbol, card, digest), vector in zip(chunk, vectors, strict=True):
                meta = {
                    "name": symbol.name,
                    "path": symbol.path,
                    "line": symbol.line,
                    "kind": symbol.kind,
                    "signature": symbol.signature,
                    "model": self._embedder.model,
                }
                rows.append((key, card, meta, digest, vector_literal(vector)))
            try:
                embedded += await self._store.upsert_many("code", project_root, rows)
            except Exception:  # noqa: BLE001 - 写入失败保留旧索引
                logger.warning("rag.index_upsert_failed", exc_info=True)
                return IndexReport(total=len(cards), embedded=embedded, failed=True)

        try:
            deleted = await self._store.delete_missing("code", project_root, list(cards))
        except Exception:  # noqa: BLE001 - 清理失败保留旧行，下轮重试
            logger.warning("rag.index_cleanup_failed", exc_info=True)
            return IndexReport(total=len(cards), embedded=embedded, failed=True)
        return IndexReport(
            total=len(cards), embedded=embedded, deleted=deleted, failed=False
        )
