"""pgvector 存储：upsert、模型过滤、阈值、增量清理。"""

from __future__ import annotations

from typing import Any

from devprompt_ai.harness.embeddings import vector_literal
from devprompt_ai.memory.pg.vector_store import PgVectorStore


def _vec(index: int) -> list[float]:
    values = [0.0] * 1024
    values[index] = 1.0
    return values


async def test_upsert_search_and_cleanup(pg_pool: Any) -> None:
    store = PgVectorStore(pg_pool)
    await store.upsert_many(
        "code",
        "/project",
        [
            ("a", "alpha", {"model": "m1", "name": "Alpha"}, "h1", vector_literal(_vec(0))),
            ("b", "beta", {"model": "m1", "name": "Beta"}, "h2", vector_literal(_vec(1))),
        ],
    )

    assert await store.load_hashes("code", "/project") == {"a": "h1", "b": "h2"}
    assert await store.count("code", "/project") == 2

    hits = await store.search(
        "code", "/project", _vec(0), limit=5, min_score=0.5, model="m1"
    )
    assert [hit.source_id for hit in hits] == ["a"]
    assert hits[0].meta["name"] == "Alpha"
    assert hits[0].score == 1.0

    assert await store.search(
        "code", "/project", _vec(0), limit=5, min_score=0.0, model="m2"
    ) == []

    await store.upsert_many(
        "code",
        "/project",
        [("a", "alpha2", {"model": "m1", "name": "Alpha"}, "h3", vector_literal(_vec(0)))],
    )
    assert await store.load_hashes("code", "/project") == {"a": "h3", "b": "h2"}
    assert await store.count("code", "/project") == 2

    assert await store.delete_missing("code", "/project", ["a"]) == 1
    assert await store.count("code", "/project") == 1
    assert await store.delete_scope("code", "/project") == 1
    assert await store.count("code", "/project") == 0


async def test_embedding_column_is_not_dimension_locked(pg_pool: Any) -> None:
    """换维度模型不再要求重建表：列只约束为 vector，维度由客户端按 model 校验。"""
    store = PgVectorStore(pg_pool)
    await store.upsert_many(
        "code",
        "/dims",
        [
            (
                "x",
                "x",
                {"model": "m3", "name": "X"},
                "hx",
                vector_literal([1.0, 0.0, 0.0]),
            )
        ],
    )
    try:
        hits = await store.search(
            "code", "/dims", [1.0, 0.0, 0.0], limit=1, min_score=0.5, model="m3"
        )
        assert [hit.source_id for hit in hits] == ["x"]
    finally:
        await store.delete_scope("code", "/dims")
