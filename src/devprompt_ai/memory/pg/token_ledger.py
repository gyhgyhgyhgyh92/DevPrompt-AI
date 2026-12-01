"""token 账本（PostgreSQL，2026-11-30）：按轮记账，供成本汇总与压缩经济性判断。

只记数字，不记正文与原句。
"""

from __future__ import annotations

import asyncpg

from devprompt_ai.memory.pg.schema import init_schema


class PgTokenLedger:
    """``TokenLedger`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def record(
        self,
        *,
        session_id: str,
        model_id: str = "",
        run_id: str = "",
        turn_index: int = 0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
    ) -> None:
        await self._pool.execute(
            "INSERT INTO token_ledger"
            " (session_id, run_id, turn_index, model_id,"
            " prompt_tokens, completion_tokens, cached_tokens)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7)",
            session_id,
            run_id,
            turn_index,
            model_id,
            prompt_tokens,
            completion_tokens,
            cached_tokens,
        )

    async def totals(self, session_id: str) -> dict[str, int]:
        """会话累计用量；无记录时返回全 0（不抛异常）。"""
        row = await self._pool.fetchrow(
            "SELECT COALESCE(SUM(prompt_tokens), 0) AS p,"
            " COALESCE(SUM(completion_tokens), 0) AS c,"
            " COALESCE(SUM(cached_tokens), 0) AS k"
            " FROM token_ledger WHERE session_id = $1",
            session_id,
        )
        if row is None:
            return {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
        return {
            "prompt_tokens": int(row["p"]),
            "completion_tokens": int(row["c"]),
            "cached_tokens": int(row["k"]),
        }
