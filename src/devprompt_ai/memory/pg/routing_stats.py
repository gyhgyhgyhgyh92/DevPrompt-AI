"""模型路由统计（PostgreSQL，2026-11-30）：bandit 的胜率与延迟来源。

只记聚合计数，不记原句、不记请求内容。``ON CONFLICT ... DO UPDATE`` 的写法
与 SQLite 完全一致（PG 原生支持 ``excluded`` 伪表），只有占位符与时间函数不同。
"""

from __future__ import annotations

import asyncpg

from devprompt_ai.memory.pg.schema import NOW_SQL, init_schema


class PgRoutingStats:
    """``RoutingStats`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def record(
        self,
        *,
        model_id: str,
        task_kind: str,
        success: bool,
        latency_ms: int,
    ) -> None:
        await self._pool.execute(
            "INSERT INTO routing_stats (model_id, task_kind, attempts, successes,"
            " total_latency_ms) VALUES ($1, $2, 1, $3, $4)"
            " ON CONFLICT (model_id, task_kind) DO UPDATE SET"
            " attempts = routing_stats.attempts + 1,"
            " successes = routing_stats.successes + excluded.successes,"
            " total_latency_ms = routing_stats.total_latency_ms + excluded.total_latency_ms,"
            f" updated_at = {NOW_SQL}",
            model_id,
            task_kind,
            1 if success else 0,
            max(0, latency_ms),
        )

    async def load_all(self) -> dict[tuple[str, str], tuple[int, int, int]]:
        """返回 {(model_id, task_kind): (attempts, successes, total_latency_ms)}。"""
        rows = await self._pool.fetch(
            "SELECT model_id, task_kind, attempts, successes, total_latency_ms FROM routing_stats"
        )
        return {
            (str(r["model_id"]), str(r["task_kind"])): (
                int(r["attempts"]),
                int(r["successes"]),
                int(r["total_latency_ms"]),
            )
            for r in rows
        }
