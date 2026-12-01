"""会话事件存储（PostgreSQL，2026-11-30）：seq 事务内分配 + 增量重放。

**与 SQLite 版的关键差异（修复竞态）**：SQLite 用 ``BEGIN IMMEDIATE`` 拿库级写锁，
``SELECT MAX(seq)+1`` 因此在锁内执行，天然串行。PostgreSQL 的 ``BEGIN`` 不会替
聚合读加行锁——两个并发事务会算出同一个 seq，其中一个撞 ``(session_id, seq)``
主键。这里用**事务级 advisory lock** 把同一会话的分配串行化：

    SELECT pg_advisory_xact_lock(hashtext($1)::bigint);

锁随事务结束自动释放，跨连接生效；不同 session 的 hash 不同，互不阻塞。
主键保留为最终防线（真撞了会抛 UniqueViolation，而不是静默写坏）。
"""

from __future__ import annotations

import json
import logging
from typing import Any

import asyncpg

from devprompt_ai.common.hashing import sha256_hex
from devprompt_ai.domain.events import RunEvent
from devprompt_ai.memory.pg.schema import init_schema

logger = logging.getLogger(__name__)

_DEFAULT_LIMIT = 500


def _event_checksum(session_id: str, seq: int, event_type: str, body: str) -> str:
    """事件完整性校验和：任何一列被篡改或截断都能在启动时发现。"""
    return sha256_hex(f"{session_id}|{seq}|{event_type}|{body}")


def _row_to_event(row: asyncpg.Record) -> RunEvent:
    try:
        data = json.loads(row["payload"])
    except (TypeError, json.JSONDecodeError):
        data = {}
    return RunEvent(
        session_id=str(row["session_id"]),
        seq=int(row["seq"]),
        type=str(row["type"]),
        payload=data if isinstance(data, dict) else {},
        run_id=str(row["run_id"] or ""),
        created_at=str(row["created_at"] or ""),
    )


class PgEventStore:
    """``EventStore`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def verify_checksums(self, *, limit: int = 50) -> int:
        """启动校验：复核已写 checksum 的事件行，返回不匹配数量（旧行空 checksum 跳过）。

        只告警不删改——重放按 seq 语义进行，缺行由调用方按「未覆盖」披露。
        """
        rows = await self._pool.fetch(
            "SELECT session_id, seq, type, payload, checksum FROM run_events WHERE checksum <> ''"
        )
        mismatched: list[int] = []
        for row in rows:
            expected = _event_checksum(
                str(row["session_id"]), int(row["seq"]), str(row["type"]), str(row["payload"])
            )
            if expected != row["checksum"]:
                mismatched.append(int(row["seq"]))
                if len(mismatched) >= limit:
                    break
        if mismatched:
            logger.warning(
                "events.checksum_mismatch",
                extra={"count": len(mismatched), "seqs": mismatched[:limit]},
            )
        return len(mismatched)

    async def append(
        self,
        session_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        run_id: str = "",
    ) -> RunEvent:
        body = json.dumps(payload or {}, ensure_ascii=False)
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)", session_id)
            seq = int(
                await conn.fetchval(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE session_id = $1",
                    session_id,
                )
            )
            created_at = await conn.fetchval(
                "INSERT INTO run_events (session_id, seq, run_id, type, payload, checksum)"
                " VALUES ($1, $2, $3, $4, $5, $6) RETURNING created_at",
                session_id,
                seq,
                run_id,
                event_type,
                body,
                _event_checksum(session_id, seq, event_type, body),
            )
        return RunEvent(
            session_id=session_id,
            seq=seq,
            type=event_type,
            payload=payload or {},
            run_id=run_id,
            created_at=str(created_at or ""),
        )

    async def since(
        self, session_id: str, seq: int, *, limit: int = _DEFAULT_LIMIT
    ) -> list[RunEvent]:
        """返回 seq 之后的事件（升序）；limit 截断用于流式分页。"""
        rows = await self._pool.fetch(
            "SELECT session_id, seq, type, payload, run_id, created_at"
            " FROM run_events WHERE session_id = $1 AND seq > $2"
            " ORDER BY seq ASC LIMIT $3",
            session_id,
            seq,
            limit,
        )
        return [_row_to_event(row) for row in rows]

    async def before(
        self, session_id: str, seq: int, *, limit: int = _DEFAULT_LIMIT
    ) -> list[RunEvent]:
        """返回 seq 之前的事件（取最近 limit 条后翻正）——冷启动回填用。"""
        rows = await self._pool.fetch(
            "SELECT session_id, seq, type, payload, run_id, created_at"
            " FROM run_events WHERE session_id = $1 AND seq < $2"
            " ORDER BY seq DESC LIMIT $3",
            session_id,
            seq,
            limit,
        )
        return [_row_to_event(row) for row in reversed(rows)]

    async def last_seq(self, session_id: str) -> int:
        value = await self._pool.fetchval(
            "SELECT COALESCE(MAX(seq), 0) FROM run_events WHERE session_id = $1", session_id
        )
        return int(value or 0)
