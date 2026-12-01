"""Metrics 告警持久化（PostgreSQL，2026-11-30）：活跃去重、冷却与恢复历史。

SQLite 版用 ``BEGIN IMMEDIATE`` 把「读活跃集 → 判新增/更新 → 补 resolved」整体串行。
PostgreSQL 的普通事务不阻止两个事务同时读到空活跃集、双双 INSERT 撞部分唯一索引，
因此改用**作用域级 advisory lock**（按 scope_kind + scope_key 取值），锁随事务结束释放。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg

from devprompt_ai.domain.obs.contract.query import AlertDraft, AlertRecord
from devprompt_ai.memory.pg.schema import init_schema

_COLUMNS = (
    "alert_id, rule_id, severity, status, scope_kind, scope_key, metric, observed,"
    " threshold, message, first_seen_at, last_seen_at, resolved_at, cooldown_until,"
    " schema_version"
)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(row: asyncpg.Record) -> AlertRecord:
    return AlertRecord(
        alert_id=str(row["alert_id"]),
        rule_id=str(row["rule_id"]),
        severity=str(row["severity"]),
        status=str(row["status"]),
        scope_kind=str(row["scope_kind"]),
        scope_key=str(row["scope_key"]),
        metric=str(row["metric"]),
        observed=float(row["observed"]),
        threshold=float(row["threshold"]),
        message=str(row["message"]),
        first_seen_at=str(row["first_seen_at"]),
        last_seen_at=str(row["last_seen_at"]),
        resolved_at=str(row["resolved_at"] or ""),
        cooldown_until=str(row["cooldown_until"] or ""),
        schema_version=int(row["schema_version"]),
    )


class PgAlertStore:
    """``AlertStore`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool, *, cooldown_s: int = 300) -> None:
        self._pool = pool
        self._cooldown_s = max(0, cooldown_s)

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def sync_alerts(
        self, drafts: list[AlertDraft], *, scope_kind: str, scope_key: str
    ) -> None:
        """把一次评估的告警集合同步到该 scope：新增/更新活跃项，缺失项置 resolved。"""
        now = _now()
        cooldown_until = (datetime.now(UTC) + timedelta(seconds=self._cooldown_s)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext($1)::bigint)",
                f"{scope_kind}:{scope_key}",
            )
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM metrics_alerts"  # noqa: S608 - 常量列名
                " WHERE scope_kind = $1 AND scope_key = $2 AND status = 'active'",
                scope_kind,
                scope_key,
            )
            by_key = {
                (str(r["rule_id"]), str(r["scope_kind"]), str(r["scope_key"])): r for r in rows
            }
            seen: set[tuple[str, str, str]] = set()
            for draft in drafts:
                key = (draft.rule_id, draft.scope_kind, draft.scope_key)
                seen.add(key)
                row = by_key.get(key)
                if row is None:
                    await conn.execute(
                        f"INSERT INTO metrics_alerts ({_COLUMNS})"  # noqa: S608
                        " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)",
                        uuid.uuid4().hex,
                        draft.rule_id,
                        draft.severity,
                        "active",
                        draft.scope_kind,
                        draft.scope_key,
                        draft.metric,
                        float(draft.observed),
                        float(draft.threshold),
                        draft.message,
                        now,
                        now,
                        "",
                        cooldown_until,
                        1,
                    )
                else:
                    await conn.execute(
                        "UPDATE metrics_alerts SET severity = $1, observed = $2,"
                        " threshold = $3, message = $4, last_seen_at = $5, cooldown_until = $6"
                        " WHERE alert_id = $7",
                        draft.severity,
                        float(draft.observed),
                        float(draft.threshold),
                        draft.message,
                        now,
                        cooldown_until,
                        str(row["alert_id"]),
                    )
            for key, row in by_key.items():
                if key in seen:
                    continue
                await conn.execute(
                    "UPDATE metrics_alerts SET status = 'resolved', resolved_at = $1,"
                    " last_seen_at = $2 WHERE alert_id = $3",
                    now,
                    now,
                    str(row["alert_id"]),
                )

    async def list_alerts(
        self, *, status: str = "", limit: int = 50, offset: int = 0
    ) -> list[AlertRecord]:
        sql = f"SELECT {_COLUMNS} FROM metrics_alerts"  # noqa: S608 - 常量列名
        params: list[Any] = []
        if status:
            sql += " WHERE status = $1"
            params.append(status)
            sql += " ORDER BY last_seen_at DESC LIMIT $2 OFFSET $3"
            params.extend([max(1, limit), max(0, offset)])
        else:
            sql += " ORDER BY last_seen_at DESC LIMIT $1 OFFSET $2"
            params.extend([max(1, limit), max(0, offset)])
        rows = await self._pool.fetch(sql, *params)
        return [_record(row) for row in rows]
