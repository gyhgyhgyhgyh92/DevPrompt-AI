"""Trace 存储（PostgreSQL，2026-11-30）：完整事件落库、调用链查询与会话级聚合。

三模块通过 ``TraceStore/TraceReader`` 端口访问，本模块是唯一实现。

两处方言映射：``json_extract(attributes_json,'$.x')`` → ``attributes_json->>'x'``；
``?`` 占位符按条件顺序编号为 ``$n``（动态 WHERE 无法用固定编号）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg

from devprompt_ai.domain.obs.contract.query import AggregateQuery, MetricSeries, TraceQuery
from devprompt_ai.domain.obs.contract.trace import TraceEvent, TraceSummary
from devprompt_ai.domain.obs.metrics.aggregate import build_series, rows_from_dicts
from devprompt_ai.memory.pg.schema import init_schema

_COLUMNS = (
    "trace_id, seq, event_id, session_id, turn_id, turn_index, run_id, parent_id,"
    " kind, name, status, started_at, ended_at, duration_ms, input_json, output_json,"
    " error_json, attributes_json, schema_version"
)
_MAX_ROWS = 50000

_INSERT_EVENT = (
    f"INSERT INTO trace_events ({_COLUMNS})"  # noqa: S608 - 常量列名
    " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)"
    " ON CONFLICT (trace_id, seq) DO UPDATE SET event_id = excluded.event_id,"
    " session_id = excluded.session_id, turn_id = excluded.turn_id,"
    " turn_index = excluded.turn_index, run_id = excluded.run_id,"
    " parent_id = excluded.parent_id, kind = excluded.kind, name = excluded.name,"
    " status = excluded.status, started_at = excluded.started_at,"
    " ended_at = excluded.ended_at, duration_ms = excluded.duration_ms,"
    " input_json = excluded.input_json, output_json = excluded.output_json,"
    " error_json = excluded.error_json,"
    " attributes_json = excluded.attributes_json::jsonb,"
    " schema_version = excluded.schema_version"
)

_SUMMARY_SQL = (
    # SQLite 允许 GROUP BY 下直接选裸列（取任意行）；PostgreSQL 要求非聚合列进 GROUP BY。
    # 一个 trace 的同批事件必属同一会话，故 MIN() 只是让语义显式化，不改变取值。
    "SELECT trace_id, MIN(session_id) AS session_id,"
    " MAX(CASE WHEN kind='turn.start' THEN turn_id END) AS turn_id,"
    " MIN(turn_index) AS min_turn, MIN(started_at) AS min_start, MAX(ended_at) AS max_end,"
    " COUNT(*) AS total,"
    " SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,"
    " SUM(CASE WHEN status='partial' THEN 1 ELSE 0 END) AS partial,"
    " MAX(CASE WHEN kind='turn.start' THEN attributes_json->>'input_hash' END) AS input_hash"
)


def _summary(row: asyncpg.Record) -> TraceSummary:
    failed = int(row["failed"] or 0)
    partial = int(row["partial"] or 0)
    return TraceSummary(
        trace_id=str(row["trace_id"]),
        session_id=str(row["session_id"]),
        turn_id=str(row["turn_id"] or ""),
        turn_index=int(row["min_turn"] or 0),
        started_at=str(row["min_start"] or ""),
        ended_at=str(row["max_end"] or ""),
        event_count=int(row["total"] or 0),
        failed_count=failed,
        input_hash=str(row["input_hash"] or ""),
        status="failed" if failed else ("partial" if partial else "ok"),
    )


class _Where:
    """动态 WHERE 构造器：按加入顺序把 ``?`` 换成 ``$1..$n``。"""

    def __init__(self) -> None:
        self._clauses: list[str] = []
        self.params: list[Any] = []

    def add(self, template: str, value: Any) -> None:
        self.params.append(value)
        self._clauses.append(template.format(n=len(self.params)))

    @property
    def sql(self) -> str:
        return f" WHERE {' AND '.join(self._clauses)}" if self._clauses else ""


class PgTraceStore:
    """``TraceStore`` 与 ``TraceReader`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def append_events(self, events: list[TraceEvent]) -> None:
        if not events:
            return
        rows = [event.to_row() for event in events]
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.executemany(_INSERT_EVENT, rows)

    async def list_traces(self, session_id: str, *, limit: int = 200) -> list[TraceSummary]:
        rows = await self._pool.fetch(
            _SUMMARY_SQL + " FROM trace_events WHERE session_id = $1 GROUP BY trace_id"
            " ORDER BY MIN(turn_index) ASC LIMIT $2",
            session_id,
            limit,
        )
        return [_summary(row) for row in rows]

    async def query_events(self, query: TraceQuery) -> tuple[list[TraceEvent], bool, int]:
        where = _Where()
        if query.session_id:
            where.add("session_id = ${n}", query.session_id)
        if query.trace_id:
            where.add("trace_id = ${n}", query.trace_id)
        if query.kind:
            where.add("kind = ${n}", query.kind)
        if query.from_ts:
            where.add("started_at >= ${n}", query.from_ts)
        if query.to_ts:
            where.add("started_at <= ${n}", query.to_ts)
        # cursor 是「已读行偏移」而非 seq：seq 按 trace 独立编号，多轮时用 seq 过滤会
        # 交错并漏掉后续 trace 的小 seq 事件。
        limit_n = len(where.params) + 1
        offset_n = len(where.params) + 2
        sql = (
            f"SELECT {_COLUMNS} FROM trace_events{where.sql}"  # noqa: S608 - 常量列名
            " ORDER BY turn_index ASC, started_at ASC, trace_id ASC, seq ASC"
            f" LIMIT ${limit_n} OFFSET ${offset_n}"
        )
        rows = await self._pool.fetch(
            sql, *where.params, max(1, query.limit) + 1, max(0, query.cursor)
        )
        has_more = len(rows) > query.limit
        kept = rows[: query.limit]
        events = [TraceEvent.from_row(tuple(row)) for row in kept]
        next_cursor = query.cursor + len(events) if has_more and events else 0
        return events, has_more, next_cursor

    async def trace_summary(self, trace_id: str) -> TraceSummary | None:
        row = await self._pool.fetchrow(
            _SUMMARY_SQL + " FROM trace_events WHERE trace_id = $1 GROUP BY trace_id", trace_id
        )
        return _summary(row) if row is not None else None

    async def list_trace_events(self, trace_id: str) -> list[TraceEvent]:
        rows = await self._pool.fetch(
            f"SELECT {_COLUMNS} FROM trace_events WHERE trace_id = $1 ORDER BY seq ASC",  # noqa: S608
            trace_id,
        )
        return [TraceEvent.from_row(tuple(row)) for row in rows]

    async def get_event(self, event_id: str) -> TraceEvent | None:
        row = await self._pool.fetchrow(
            f"SELECT {_COLUMNS} FROM trace_events WHERE event_id = $1 LIMIT 1",  # noqa: S608
            event_id,
        )
        return TraceEvent.from_row(tuple(row)) if row is not None else None

    async def aggregate(self, query: AggregateQuery) -> list[MetricSeries]:
        where = _Where()
        if query.session_id:
            where.add("session_id = ${n}", query.session_id)
        if query.trace_id:
            where.add("trace_id = ${n}", query.trace_id)
        if query.from_ts:
            where.add("started_at >= ${n}", query.from_ts)
        if query.to_ts:
            where.add("started_at <= ${n}", query.to_ts)
        sql = (
            "SELECT kind, name, status, turn_index, duration_ms, started_at,"
            " COALESCE(attributes_json->>'model_id', '') AS model_id,"
            " COALESCE((attributes_json->>'tokens')::bigint, 0) AS tokens"
            f" FROM trace_events{where.sql} ORDER BY started_at ASC LIMIT {_MAX_ROWS}"
        )
        rows = await self._pool.fetch(sql, *where.params)
        items = [
            {
                "kind": row["kind"],
                "name": row["name"],
                "status": row["status"],
                "turn_index": row["turn_index"],
                "duration_ms": row["duration_ms"],
                "started_at": row["started_at"],
                "model_id": row["model_id"],
                "tokens": row["tokens"],
            }
            for row in rows
        ]
        return build_series(
            rows_from_dicts(items),
            dimension=query.group_by,
            bucket=query.bucket,
            percentiles=query.percentiles,
            limit=query.limit,
        )

    async def last_seq(self, trace_id: str) -> int:
        value = await self._pool.fetchval(
            "SELECT COALESCE(MAX(seq), 0) FROM trace_events WHERE trace_id = $1", trace_id
        )
        return int(value or 0)

    async def cleanup_expired(self, retention_days: int) -> int:
        if retention_days <= 0:
            return 0
        cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%S")
        status = await self._pool.execute("DELETE FROM trace_events WHERE started_at < $1", cutoff)
        return int(status.rsplit(" ", 1)[-1])
