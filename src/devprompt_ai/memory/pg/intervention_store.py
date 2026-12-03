"""干预记录存储（PostgreSQL，2026-11-30）：pending 注册与「第一应答获胜」。

条件更新 ``WHERE status = 'pending'`` 仍是唯一裁决点：第二个客户端的应答返回
False，API 层据此回 404/409，不会出现「两个端各选一个答案」。PG 的 UPDATE 本身
持有行锁，天然串行化两个并发 resolve。

与 SQLite 版的差异：``register`` 用 ``INSERT ... RETURNING`` 一次取回整行，
不再「插入后回查」（少了往返，也没有「回查落空」这种不可能分支）。
"""

from __future__ import annotations

import json
import uuid
from typing import Any, cast

import asyncpg

from devprompt_ai.domain.interventions import (
    VALID_DECISIONS,
    Intervention,
    InterventionKind,
    InterventionStatus,
)
from devprompt_ai.memory.pg.schema import NOW_SQL, init_schema

_COLUMNS = (
    "request_id, session_id, run_id, kind, payload, status, decision, answer,"
    " created_at, resolved_at"
)


def _row_to_intervention(row: asyncpg.Record) -> Intervention:
    try:
        data = json.loads(row["payload"])
    except (TypeError, json.JSONDecodeError):
        data = {}
    return Intervention(
        request_id=str(row["request_id"]),
        session_id=str(row["session_id"]),
        run_id=str(row["run_id"] or ""),
        kind=cast(InterventionKind, str(row["kind"])),
        payload=data if isinstance(data, dict) else {},
        status=cast(InterventionStatus, str(row["status"])),
        decision=str(row["decision"] or ""),
        answer=str(row["answer"] or ""),
        created_at=str(row["created_at"] or ""),
        resolved_at=str(row["resolved_at"]) if row["resolved_at"] else None,
    )


class PgInterventionStore:
    """``InterventionStore`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def register(
        self,
        session_id: str,
        *,
        run_id: str = "",
        kind: InterventionKind = "question",
        payload: dict[str, Any] | None = None,
    ) -> Intervention:
        row = await self._pool.fetchrow(
            "INSERT INTO interventions (request_id, session_id, run_id, kind, payload)"
            f" VALUES ($1, $2, $3, $4, $5) RETURNING {_COLUMNS}",
            uuid.uuid4().hex,
            session_id,
            run_id,
            kind,
            json.dumps(payload or {}, ensure_ascii=False),
        )
        if row is None:  # pragma: no cover - RETURNING 必然返回一行，仅防御
            raise RuntimeError("interventions 插入未返回行")
        return _row_to_intervention(row)

    async def resolve(self, request_id: str, decision: str, answer: str = "") -> bool:
        """返回是否由本次调用裁决成功；已裁决或不存在返回 False。"""
        if decision not in VALID_DECISIONS:
            raise ValueError(f"非法裁决：{decision!r}")
        status = await self._pool.execute(
            "UPDATE interventions SET status = 'resolved', decision = $1, answer = $2,"
            f" resolved_at = {NOW_SQL}"
            " WHERE request_id = $3 AND status = 'pending'",
            decision,
            answer,
            request_id,
        )
        return bool(status.endswith(" 1"))

    async def get(self, request_id: str) -> Intervention | None:
        row = await self._pool.fetchrow(
            f"SELECT {_COLUMNS} FROM interventions WHERE request_id = $1",  # noqa: S608
            request_id,
        )
        return _row_to_intervention(row) if row else None

    async def pending(self, session_id: str) -> list[Intervention]:
        rows = await self._pool.fetch(
            f"SELECT {_COLUMNS} FROM interventions"  # noqa: S608
            " WHERE session_id = $1 AND status = 'pending' ORDER BY created_at ASC, ctid ASC",
            session_id,
        )
        return [_row_to_intervention(row) for row in rows]

    async def cancel_pending(self, session_id: str) -> int:
        """会话中止/结束时清场：未裁决的置 cancelled，避免永远挂起。"""
        status = await self._pool.execute(
            "UPDATE interventions SET status = 'cancelled',"
            f" resolved_at = {NOW_SQL}"
            " WHERE session_id = $1 AND status = 'pending'",
            session_id,
        )
        return int(status.rsplit(" ", 1)[-1])
