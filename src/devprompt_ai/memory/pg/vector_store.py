"""业务库 pgvector 存储（2026-12 RAG）。

一张表服务两个用途：``code``（符号卡）与 ``turn``（历史方案）。只写不读向量本身；
写入时把向量序列化成 ``[0.1,0.2,...]`` 并强转 ``$n::vector``，避免引入 numpy /
pgvector-python 与 asyncpg codec。

所有方法失败都向上抛（写入方是后台任务/旁路，由调用方决定是否告警）；查询失败
由 service 捕获后降级为纯词法。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import asyncpg

from devprompt_ai.domain.models import VectorHit
from devprompt_ai.memory.pg.schema import NOW_SQL, init_schema

#: (source_id, text, meta, content_hash, embedding_literal)
VectorRow = tuple[str, str, dict[str, Any], str, str]

_UPSERT_SQL = f"""
INSERT INTO vector_entries
  (namespace, scope, source_id, chunk_index, text, meta, embedding, content_hash)
VALUES ($1, $2, $3, 0, $4, $5, $6::vector, $7)
ON CONFLICT (namespace, scope, source_id, chunk_index) DO UPDATE SET
  text = excluded.text,
  meta = excluded.meta,
  embedding = excluded.embedding,
  content_hash = excluded.content_hash,
  updated_at = ({NOW_SQL})
"""

_SEARCH_SQL = """
SELECT source_id, text, meta, 1 - (embedding <=> $1::vector) AS score
FROM vector_entries
WHERE namespace = $2
  AND scope = $3
  AND meta->>'model' = $4
  AND 1 - (embedding <=> $1::vector) >= $5
ORDER BY embedding <=> $1::vector
LIMIT $6
"""


def _literal(vector: Sequence[float]) -> str:
    return json.dumps(list(vector), separators=(",", ":"))


def _meta(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}
    return dict(raw) if isinstance(raw, dict) else {}


class PgVectorStore:
    """``vector_entries`` 的读写端口。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        await init_schema(self._pool)

    async def load_hashes(self, namespace: str, scope: str) -> dict[str, str]:
        """``source_id -> content_hash``：增量索引只嵌入变化的行。"""
        rows = await self._pool.fetch(
            "SELECT source_id, content_hash FROM vector_entries"
            " WHERE namespace = $1 AND scope = $2",
            namespace,
            scope,
        )
        return {str(row["source_id"]): str(row["content_hash"]) for row in rows}

    async def upsert_many(
        self, namespace: str, scope: str, rows: Sequence[VectorRow]
    ) -> int:
        if not rows:
            return 0
        await self._pool.executemany(
            _UPSERT_SQL,
            [
                (
                    namespace,
                    scope,
                    source_id,
                    text,
                    json.dumps(meta, ensure_ascii=False),
                    embedding,
                    content_hash,
                )
                for source_id, text, meta, content_hash, embedding in rows
            ],
        )
        return len(rows)

    async def delete_missing(
        self, namespace: str, scope: str, keep_ids: Sequence[str]
    ) -> int:
        """清理已从符号表/历史中消失的行；``keep_ids`` 为空时清空该 scope。"""
        status = await self._pool.execute(
            "DELETE FROM vector_entries"
            " WHERE namespace = $1 AND scope = $2"
            "   AND NOT (source_id = ANY($3::text[]))",
            namespace,
            scope,
            list(keep_ids),
        )
        return int(status.rsplit(" ", 1)[-1])

    async def search(
        self,
        namespace: str,
        scope: str,
        embedding: Sequence[float],
        *,
        limit: int,
        min_score: float = 0.0,
        model: str = "",
    ) -> list[VectorHit]:
        rows = await self._pool.fetch(
            _SEARCH_SQL,
            _literal(embedding),
            namespace,
            scope,
            model,
            float(min_score),
            max(1, int(limit)),
        )
        return [
            VectorHit(
                source_id=str(row["source_id"]),
                text=str(row["text"]),
                score=float(row["score"]),
                meta=_meta(row["meta"]),
            )
            for row in rows
        ]

    async def count(self, namespace: str, scope: str) -> int:
        value = await self._pool.fetchval(
            "SELECT count(*) FROM vector_entries WHERE namespace = $1 AND scope = $2",
            namespace,
            scope,
        )
        return int(value or 0)

    async def delete_scope(self, namespace: str, scope: str) -> int:
        status = await self._pool.execute(
            "DELETE FROM vector_entries WHERE namespace = $1 AND scope = $2",
            namespace,
            scope,
        )
        return int(status.rsplit(" ", 1)[-1])
