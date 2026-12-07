"""召回统计（2026-12-06）：记忆被真正注入过多少次、被多少种问法命中。

巩固门禁原先用「同一段文本在多个会话里出现」近似「被反复用到」，但自由文本
几乎不会逐字重复，长期层因此永远是空的。这里记录真实注入行为：每次召回把
命中的 ``memory_id`` 与问法哈希落库，巩固时据此判断「是否真的被用上」。

失败一律降级：统计只是增强，不能因为写不进去而影响召回本身。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any

from devprompt_ai.memory.pg.schema import NOW_SQL
from devprompt_ai.observability.logging import emit_warning

#: 单次召回最多记多少条，防御异常放大。
MAX_PER_CALL = 50

_RECORD_SQL = f"""
INSERT INTO memory_recall (bank, memory_id, query_hash, hits)
VALUES ($1, $2, $3, 1)
ON CONFLICT (bank, memory_id, query_hash)
DO UPDATE SET hits = memory_recall.hits + 1, last_at = ({NOW_SQL})
"""

_LOAD_SQL = """
SELECT memory_id, SUM(hits)::int AS recall_count, COUNT(*)::int AS unique_queries
FROM memory_recall
WHERE bank = $1
GROUP BY memory_id
"""


def query_hash(query: str) -> str:
    """问法归一化后的短哈希：同一句话带空格差异不算不同问法。"""
    normalized = " ".join(query.split()).strip().lower()
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:16]


class PgRecallStats:
    """``memory_recall`` 表的读写端口。"""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def record(self, bank: str, query: str, memory_ids: Sequence[str]) -> None:
        ids = [str(item) for item in memory_ids if item][:MAX_PER_CALL]
        if not ids:
            return
        digest = query_hash(query)
        try:
            await self._pool.executemany(_RECORD_SQL, [(bank, mid, digest) for mid in ids])
        except Exception as exc:  # noqa: BLE001 - 统计是旁路
            emit_warning("memory.recall_stats_failed", op="record", reason=type(exc).__name__)

    async def load(self, bank: str) -> dict[str, tuple[int, int]]:
        """``memory_id -> (召回次数, 不同问法数)``；失败返回空表。"""
        try:
            rows = await self._pool.fetch(_LOAD_SQL, bank)
        except Exception as exc:  # noqa: BLE001 - 统计是旁路
            emit_warning("memory.recall_stats_failed", op="load", reason=type(exc).__name__)
            return {}
        return {
            str(row["memory_id"]): (int(row["recall_count"]), int(row["unique_queries"]))
            for row in rows
        }
