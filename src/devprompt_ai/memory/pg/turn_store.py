"""L1 多轮 turn 存储（PostgreSQL，2026-11-30）：append-only，一行一轮。

并发语义与 SQLite 版一致：``(session_id, turn_index)`` 唯一索引承担乐观锁，
重复提交在数据库层被拒（``TurnConflictError``），不依赖前端防抖。
PostgreSQL 下由 ``UniqueViolationError`` 触发，判定不看具体约束名——本表只有
``turn_id`` 主键与 ``(session_id, turn_index)`` 唯一索引两处，两者都意味着冲突。
"""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from devprompt_ai.domain.models import TurnRecord
from devprompt_ai.memory.pg.schema import init_schema

_COLUMNS = (
    "turn_id, session_id, turn_index, state, input, facts_json, clarifications_json, "
    "output_json, summary_json, usage_json, created_at"
)

#: 插入列不含 created_at——交给 DDL 默认值（同一时钟来源，避免 Python/库时区不一致）
_INSERT_COLUMNS = (
    "turn_id, session_id, turn_index, state, input, facts_json, clarifications_json, "
    "output_json, summary_json, usage_json"
)


class TurnConflictError(RuntimeError):
    """同一 (session_id, turn_index) 已存在：并发或重复提交。"""


def _row_to_turn(row: asyncpg.Record) -> TurnRecord:
    return TurnRecord(
        turn_id=str(row["turn_id"]),
        session_id=str(row["session_id"]),
        turn_index=int(row["turn_index"]),
        state=str(row["state"]),
        input=str(row["input"]),
        facts=list(json.loads(row["facts_json"] or "[]")),
        clarifications=dict(json.loads(row["clarifications_json"] or "{}")),
        output=list(json.loads(row["output_json"] or "[]")),
        summary=dict(json.loads(row["summary_json"] or "{}")),
        usage=dict(json.loads(row["usage_json"] or "{}")),
        created_at=str(row["created_at"]),
    )


class PgTurnStore:
    """``TurnStore`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def append(self, turn: TurnRecord) -> None:
        try:
            await self._pool.execute(
                f"INSERT INTO forge_turns ({_INSERT_COLUMNS})"  # noqa: S608 - 常量列名
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                turn.turn_id,
                turn.session_id,
                turn.turn_index,
                turn.state,
                turn.input,
                json.dumps(turn.facts, ensure_ascii=False),
                json.dumps(turn.clarifications, ensure_ascii=False),
                json.dumps(turn.output, ensure_ascii=False),
                json.dumps(turn.summary, ensure_ascii=False),
                json.dumps(turn.usage, ensure_ascii=False),
            )
        except asyncpg.UniqueViolationError as exc:
            raise TurnConflictError(
                f"turn 已存在：session={turn.session_id} index={turn.turn_index}"
            ) from exc

    async def finish(
        self,
        turn_id: str,
        *,
        state: str,
        facts: list[dict[str, Any]],
        clarifications: dict[str, str],
        output: list[dict[str, Any]],
        summary: dict[str, Any],
        usage: dict[str, Any],
    ) -> None:
        """回填占位 turn 的产出（append 后只 UPDATE 一次，仍保持一轮一行）。"""
        await self._pool.execute(
            "UPDATE forge_turns SET state=$1, facts_json=$2, clarifications_json=$3,"
            " output_json=$4, summary_json=$5, usage_json=$6 WHERE turn_id=$7",
            state,
            json.dumps(facts, ensure_ascii=False),
            json.dumps(clarifications, ensure_ascii=False),
            json.dumps(output, ensure_ascii=False),
            json.dumps(summary, ensure_ascii=False),
            json.dumps(usage, ensure_ascii=False),
            turn_id,
        )

    async def list_for_session(
        self, session_id: str, *, limit: int | None = None, offset: int = 0
    ) -> list[TurnRecord]:
        """按 turn_index 升序返回该会话轮次。

        分页：``limit=None`` 取全部；给定 limit 时**从最新一轮往回数** offset 条、
        取 limit 条，返回仍按升序（前端「加载更早」用这个方向）。
        """
        if limit is None:
            rows = await self._pool.fetch(
                f"SELECT {_COLUMNS} FROM forge_turns WHERE session_id = $1"  # noqa: S608
                " ORDER BY turn_index ASC",
                session_id,
            )
            return [_row_to_turn(row) for row in rows]
        rows = await self._pool.fetch(
            f"SELECT {_COLUMNS} FROM forge_turns WHERE session_id = $1"  # noqa: S608
            " ORDER BY turn_index DESC LIMIT $2 OFFSET $3",
            session_id,
            limit,
            offset,
        )
        return [_row_to_turn(row) for row in reversed(rows)]

    async def load(self, turn_id: str) -> TurnRecord | None:
        row = await self._pool.fetchrow(
            f"SELECT {_COLUMNS} FROM forge_turns WHERE turn_id = $1",  # noqa: S608
            turn_id,
        )
        return _row_to_turn(row) if row is not None else None

    async def delete_after(self, session_id: str, turn_index: int) -> int:
        """物理删除 turn_index 之后的所有轮次，返回删除行数（撤销语义）。

        「撤销到第 N 轮」= 保留 1..N、删除 N+1..M。策略判断在 service 层，
        存储层只执行删除。
        """
        status = await self._pool.execute(
            "DELETE FROM forge_turns WHERE session_id = $1 AND turn_index > $2",
            session_id,
            turn_index,
        )
        return int(status.rsplit(" ", 1)[-1])
