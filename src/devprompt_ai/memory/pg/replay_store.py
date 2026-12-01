"""Replay 任务与节点结果持久化（PostgreSQL，2026-11-30）。

节点表按 ``(run_id, seq)`` 主键整表重写：``save_nodes`` 先删后插，
与 SQLite 版的 ``INSERT OR REPLACE`` 语义一致。
"""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from devprompt_ai.domain.obs.contract.query import ReplayNodeResult, ReplayRunRecord
from devprompt_ai.memory.pg.schema import init_schema

_RUN_COLUMNS = (
    "run_id, mode, status, left_trace_id, right_trace_id, matched_nodes,"
    " mismatched_nodes, missing_nodes, result_json, error_json, created_at,"
    " ended_at, schema_version"
)

#: replay 的时间戳精确到秒（无毫秒），与 SQLite 版 ``strftime('%Y-%m-%dT%H:%M:%SZ')`` 对齐。
_NOW_SECONDS = """to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')"""

_INSERT_NODE = (
    "INSERT INTO replay_nodes (run_id, seq, kind, name, match,"
    " expected_json, actual_json, diff_json) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)"
)


def _loads(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw or "{}"))
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _node_args(run_id: str, nodes: list[ReplayNodeResult]) -> list[tuple[Any, ...]]:
    return [
        (
            run_id,
            node.seq,
            node.kind,
            node.name,
            bool(node.match),
            json.dumps(node.expected, ensure_ascii=False),
            json.dumps(node.actual, ensure_ascii=False),
            json.dumps(node.diff, ensure_ascii=False),
        )
        for node in nodes
    ]


class PgReplayStore:
    """``ReplayStore`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def create_run(self, record: ReplayRunRecord, nodes: list[ReplayNodeResult]) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO replay_runs (run_id, mode, status, left_trace_id,"
                " right_trace_id, matched_nodes, mismatched_nodes, missing_nodes,"
                " result_json, error_json, created_at, ended_at, schema_version)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
                record.run_id,
                record.mode,
                record.status,
                record.left_trace_id,
                record.right_trace_id,
                record.matched_nodes,
                record.mismatched_nodes,
                record.missing_nodes,
                json.dumps(record.result, ensure_ascii=False),
                json.dumps(record.error, ensure_ascii=False),
                record.created_at,
                record.ended_at,
                record.schema_version,
            )
            if nodes:
                await conn.executemany(_INSERT_NODE, _node_args(record.run_id, nodes))

    async def save_nodes(self, run_id: str, nodes: list[ReplayNodeResult]) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("DELETE FROM replay_nodes WHERE run_id = $1", run_id)
            if nodes:
                await conn.executemany(_INSERT_NODE, _node_args(run_id, nodes))

    async def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        matched: int,
        mismatched: int,
        missing: int,
        result: dict[str, Any],
        error: dict[str, Any] | None = None,
    ) -> None:
        await self._pool.execute(
            "UPDATE replay_runs SET status = $1, matched_nodes = $2, mismatched_nodes = $3,"
            f" missing_nodes = $4, result_json = $5, error_json = $6, ended_at = {_NOW_SECONDS}"
            " WHERE run_id = $7",
            status,
            matched,
            mismatched,
            missing,
            json.dumps(result, ensure_ascii=False),
            json.dumps(error or {}, ensure_ascii=False),
            run_id,
        )

    async def get_run(self, run_id: str) -> ReplayRunRecord | None:
        row = await self._pool.fetchrow(
            f"SELECT {_RUN_COLUMNS} FROM replay_runs WHERE run_id = $1",  # noqa: S608
            run_id,
        )
        if row is None:
            return None
        return ReplayRunRecord(
            run_id=str(row["run_id"]),
            mode=str(row["mode"]),
            status=str(row["status"]),
            left_trace_id=str(row["left_trace_id"]),
            right_trace_id=str(row["right_trace_id"] or ""),
            matched_nodes=int(row["matched_nodes"]),
            mismatched_nodes=int(row["mismatched_nodes"]),
            missing_nodes=int(row["missing_nodes"]),
            result=_loads(row["result_json"]),
            error=_loads(row["error_json"]),
            created_at=str(row["created_at"]),
            ended_at=str(row["ended_at"] or ""),
            schema_version=int(row["schema_version"]),
        )

    async def list_nodes(self, run_id: str) -> list[ReplayNodeResult]:
        rows = await self._pool.fetch(
            "SELECT seq, kind, name, match, expected_json, actual_json, diff_json"
            " FROM replay_nodes WHERE run_id = $1 ORDER BY seq ASC",
            run_id,
        )
        return [
            ReplayNodeResult(
                seq=int(row["seq"]),
                kind=str(row["kind"]),
                name=str(row["name"]),
                match=bool(row["match"]),
                expected=_loads(row["expected_json"]),
                actual=_loads(row["actual_json"]),
                diff=_loads(row["diff_json"]),
            )
            for row in rows
        ]
