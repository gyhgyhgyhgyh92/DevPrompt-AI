"""运行记录存储（PostgreSQL，2026-11-30）：创建 / 推进状态 / 快照 / 幂等副作用键。

与 SQLite 版的三处差异：

1. ``latest_for_session`` 的次序兜底：SQLite 用 ``rowid DESC``，PG 无 rowid，
   改用 ``ctid DESC``（同为插入顺序的物理近似）。
2. ``mark_orphans_aborted`` 的「N 分钟前」：``strftime(..., ?)`` → ``make_interval``
   + ``to_char``，输出的仍是同格式 ISO 串，字符串比较语义不变。
3. ``record_applied_op`` 改为 ``SELECT ... FOR UPDATE`` 事务：SQLite 单写者掩盖了
   读改写的竞态，PG 并发下会丢追加，必须加行锁。
"""

from __future__ import annotations

import json
from typing import Any, cast

import asyncpg

from devprompt_ai.domain.runs import TERMINAL_RUN_STATUSES, RunRecord, RunStatus
from devprompt_ai.memory.pg.schema import NOW_SQL, init_schema

_COLUMNS = (
    "run_id, session_id, turn_index, status, stop_reason, request_id, model_id,"
    " error_code, error_message, started_at, ended_at, snapshot_json, applied_ops"
)


def _row_to_run(row: asyncpg.Record) -> RunRecord:
    return RunRecord(
        run_id=str(row["run_id"]),
        session_id=str(row["session_id"]),
        turn_index=int(row["turn_index"]),
        status=cast(RunStatus, str(row["status"])),
        stop_reason=str(row["stop_reason"] or ""),
        request_id=str(row["request_id"] or ""),
        model_id=str(row["model_id"] or ""),
        error_code=int(row["error_code"]) if row["error_code"] is not None else None,
        error_message=str(row["error_message"] or ""),
        started_at=str(row["started_at"] or ""),
        ended_at=str(row["ended_at"]) if row["ended_at"] else None,
    )


def _parse_list(raw: object) -> list[str]:
    try:
        value = json.loads(str(raw or ""))
    except (TypeError, json.JSONDecodeError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


class PgRunStore:
    """RunStore 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def create(
        self,
        *,
        run_id: str,
        session_id: str,
        turn_index: int,
        request_id: str = "",
        model_id: str = "",
    ) -> None:
        await self._pool.execute(
            "INSERT INTO runs (run_id, session_id, turn_index, status, request_id, model_id)"
            " VALUES ($1, $2, $3, 'running', $4, $5)",
            run_id,
            session_id,
            turn_index,
            request_id,
            model_id,
        )

    async def finish(
        self,
        run_id: str,
        status: RunStatus,
        *,
        stop_reason: str = "",
        error_code: int | None = None,
        error_message: str = "",
    ) -> None:
        """推进到终态；非终态传入时忽略（调用方错误不应污染记录）。"""
        if status not in TERMINAL_RUN_STATUSES:
            raise ValueError(f"finish 只接受终态：{status!r}")
        await self._pool.execute(
            "UPDATE runs SET status = $1, stop_reason = $2, error_code = $3,"
            f" error_message = $4, ended_at = {NOW_SQL}"
            " WHERE run_id = $5",
            status,
            stop_reason,
            error_code,
            error_message,
            run_id,
        )

    async def get(self, run_id: str) -> RunRecord | None:
        row = await self._pool.fetchrow(
            f"SELECT {_COLUMNS} FROM runs WHERE run_id = $1",  # noqa: S608 - 常量列名
            run_id,
        )
        return _row_to_run(row) if row else None

    async def latest_for_session(self, session_id: str) -> RunRecord | None:
        row = await self._pool.fetchrow(
            f"SELECT {_COLUMNS} FROM runs WHERE session_id = $1"  # noqa: S608
            " ORDER BY started_at DESC, ctid DESC LIMIT 1",
            session_id,
        )
        return _row_to_run(row) if row else None

    async def save_snapshot(self, run_id: str, snapshot: dict[str, Any]) -> None:
        """保存断点快照（整包 session 状态 + steps）；失败只降级，不阻断执行。"""
        await self._pool.execute(
            "UPDATE runs SET snapshot_json = $1 WHERE run_id = $2",
            json.dumps(snapshot, ensure_ascii=False, default=str),
            run_id,
        )

    async def load_snapshot(self, run_id: str) -> dict[str, Any]:
        raw = await self._pool.fetchval("SELECT snapshot_json FROM runs WHERE run_id = $1", run_id)
        if not raw:
            return {}
        try:
            value = json.loads(str(raw))
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}

    async def load_applied_ops(self, run_id: str) -> list[str]:
        """已执行的副作用键（续跑幂等：同一键不重复产生副作用）。"""
        raw = await self._pool.fetchval("SELECT applied_ops FROM runs WHERE run_id = $1", run_id)
        return _parse_list(raw)

    async def record_applied_op(self, run_id: str, op_key: str) -> None:
        """追加一个副作用键；同键幂等（重复写入不改变结果）。

        行锁保护读改写：并发 append 在 PG 下会互相覆盖，SQLite 的单写者特性把它
        掩盖了。``FOR UPDATE`` 让同一 run 的追加串行化。
        """
        if not op_key:
            return
        async with self._pool.acquire() as conn, conn.transaction():
            raw = await conn.fetchval(
                "SELECT applied_ops FROM runs WHERE run_id = $1 FOR UPDATE", run_id
            )
            keys = _parse_list(raw)
            if op_key in keys:
                return
            keys.append(op_key)
            await conn.execute(
                "UPDATE runs SET applied_ops = $1 WHERE run_id = $2",
                json.dumps(keys, ensure_ascii=False),
                run_id,
            )

    async def reopen(self, run_id: str) -> bool:
        """把崩溃/取消遗留的 run 复位为 running，供同 run_id 续跑。"""
        status = await self._pool.execute(
            "UPDATE runs SET status = 'running', ended_at = NULL"
            " WHERE run_id = $1 AND status IN ('aborted', 'error')",
            run_id,
        )
        return bool(status.endswith(" 1"))

    async def mark_orphans_aborted(self, older_than_minutes: int = 30) -> int:
        """启动自愈：把崩溃遗留的活跃 run 置 aborted。

        ``older_than_minutes=0`` 表示不限时间、立即收尾全部活跃 run——只在
        ``SingleWriterLock`` 已成功接管（旧持有者确认死亡）后调用。
        """
        status = await self._pool.execute(
            "UPDATE runs SET status = 'aborted', stop_reason = 'process-restart',"
            f" ended_at = {NOW_SQL}"
            " WHERE status IN ('queued', 'running')"
            " AND started_at < to_char(now() - make_interval(mins => $1),"
            ' \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\')',
            older_than_minutes,
        )
        return int(status.rsplit(" ", 1)[-1])
