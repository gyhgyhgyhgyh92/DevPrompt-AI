"""符号索引与真实 pgvector 的集成：增量、清理、召回。"""

from __future__ import annotations

import hashlib
from typing import Any

from devprompt_ai.domain.models import Symbol
from devprompt_ai.harness.symbol_index import SymbolIndexer, build_symbol_card
from devprompt_ai.memory.pg.vector_store import PgVectorStore


class FakeEmbedder:
    available = True
    model = "fake"

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            vector = [0.0] * 1024
            vector[(digest[0] << 8 | digest[1]) % 1024] = 1.0
            vectors.append(vector)
        return vectors


def _symbols() -> list[Symbol]:
    return [
        Symbol("SubmitButton", "src/components.tsx", 10, "function", "()"),
        Symbol("UserTable", "src/components.tsx", 20, "function", "()"),
        Symbol("formatDate", "src/utils.ts", 5, "function", "(date)"),
    ]


async def test_symbol_index_roundtrip_with_pgvector(pg_pool: Any) -> None:
    store = PgVectorStore(pg_pool)
    embedder = FakeEmbedder()
    indexer = SymbolIndexer(store, embedder)  # type: ignore[arg-type]

    first = await indexer.ensure("/project", _symbols())
    assert first.embedded == 3
    assert await store.count("code", "/project") == 3

    second = await indexer.ensure("/project", _symbols())
    assert second.embedded == 0
    assert await store.count("code", "/project") == 3

    query = (
        await embedder.embed_texts(
            [build_symbol_card(_symbols()[0], ["SubmitButton", "UserTable"])]
        )
    )[0]
    hits = await store.search(
        "code", "/project", query, limit=3, min_score=0.5, model="fake"
    )
    assert [hit.meta["name"] for hit in hits] == ["SubmitButton"]

    third = await indexer.ensure("/project", _symbols()[:2])
    assert third.embedded == 0
    assert await store.count("code", "/project") == 2
