"""符号卡索引：增量、超限截断、失败不破坏旧索引。"""

from __future__ import annotations

from typing import Any

from devprompt_ai.domain.models import Symbol
from devprompt_ai.harness.symbol_index import (
    IndexReport,
    SymbolIndexer,
    build_symbol_card,
    symbol_key,
)


class FakeStore:
    def __init__(self) -> None:
        self.hashes: dict[str, str] = {}
        self.rows: list[tuple[Any, ...]] = []
        self.deleted: list[str] | None = None

    async def load_hashes(self, namespace: str, scope: str) -> dict[str, str]:
        return dict(self.hashes)

    async def upsert_many(
        self, namespace: str, scope: str, rows: list[tuple[Any, ...]]
    ) -> int:
        for row in rows:
            self.hashes[str(row[0])] = str(row[3])
            self.rows.append(row)
        return len(rows)

    async def delete_missing(
        self, namespace: str, scope: str, keep_ids: list[str]
    ) -> int:
        self.deleted = list(keep_ids)
        return 0


class FakeEmbedder:
    available = True
    model = "fake-model"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.texts: list[str] = []

    async def embed_texts(self, texts: list[str]) -> list[list[float]] | None:
        self.texts.extend(texts)
        if self.fail:
            return None
        return [[1.0, 0.0] for _ in texts]


def _symbols() -> list[Symbol]:
    return [
        Symbol("getUserById", "src/user.ts", 10, "function", "()"),
        Symbol("UserStore", "src/store.ts", 20, "class", ""),
        Symbol("theme", "src/theme.ts", 30, "variable", ""),
    ]


def test_symbol_card_contains_subwords_and_path() -> None:
    card = build_symbol_card(_symbols()[0])
    assert "getUserById" in card
    assert "get user by id" in card
    assert "src/user.ts" in card


def test_symbol_key_is_stable() -> None:
    symbol = _symbols()[0]
    assert symbol_key(symbol) == "src/user.ts#getUserById#function#10"


async def test_index_is_incremental() -> None:
    store = FakeStore()
    embedder = FakeEmbedder()
    indexer = SymbolIndexer(store, embedder)  # type: ignore[arg-type]

    first = await indexer.ensure("/project", _symbols())
    assert first.failed is False
    assert first.total == 3
    assert first.embedded == 3
    assert len(embedder.texts) == 3
    assert set(store.deleted or []) == set(store.hashes)

    second = await indexer.ensure("/project", _symbols())
    assert second.embedded == 0
    assert len(embedder.texts) == 3

    changed = _symbols()
    changed[0] = Symbol("getUserById", "src/user.ts", 10, "function", "(id: string)")
    third = await indexer.ensure("/project", changed)
    assert third.embedded == 1
    assert len(embedder.texts) == 4


async def test_index_caps_symbols() -> None:
    store = FakeStore()
    embedder = FakeEmbedder()
    indexer = SymbolIndexer(store, embedder, max_symbols=1)  # type: ignore[arg-type]

    report = await indexer.ensure("/project", _symbols())

    assert report.total == 1
    assert len(store.rows) == 1


async def test_embed_failure_keeps_old_index() -> None:
    store = FakeStore()
    embedder = FakeEmbedder(fail=True)
    indexer = SymbolIndexer(store, embedder)  # type: ignore[arg-type]

    report = await indexer.ensure("/project", _symbols())

    assert report == IndexReport(total=3, embedded=0, failed=True)
    assert store.rows == []
    assert store.deleted is None
