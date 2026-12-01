"""启动自愈（N-1）的 PostgreSQL 版（2026-11-30）。

与 SQLite 版的对应关系（计划 §3.5）：

===============  =====================================================
SQLite           PostgreSQL
===============  =====================================================
integrity_check  WAL/页校验由 PG 自身处理；额外跑 amcheck（可用时）
逐行隔离坏行      反序列化失败的行写入 ``forge_quarantine`` 后重置列
缺表补建          ``init_schema``（幂等）
孤儿 turn 收尾    同一语义，``make_interval`` 表达时间偏移
===============  =====================================================

**永不抛异常**：体检失败不应阻止服务启动。报告只含计数与分类，不含行内容。
"""

from __future__ import annotations

import json

import asyncpg

from devprompt_ai.domain.startup_report import (
    ACTION_OK,
    ACTION_QUARANTINED,
    ACTION_REPAIRED,
    StartupRepairReport,
    record_report,
)
from devprompt_ai.memory.pg.schema import init_schema
from devprompt_ai.observability.logging import emit

#: 孤儿判定阈值（分钟）：与 SQLite 版一致，远大于单轮最长耗时。
ORPHAN_TURN_MINUTES = 30

_ORPHAN_TURNS_SQL = """
UPDATE forge_turns SET state = 'ABORTED'
 WHERE state IN ('INIT', 'AGENTIC')
   AND created_at < to_char(now() - make_interval(mins => $1),
                            'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
"""

_ORPHAN_SESSIONS_SQL = """
UPDATE forge_sessions SET state = 'ABORTED', version = version + 1,
       updated_at = to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
 WHERE state IN ('INIT', 'AGENTIC', 'RETRIEVING', 'PROBING', 'GENERATING', 'RANKING')
   AND session_id IN (
     SELECT session_id FROM forge_turns
      WHERE state = 'ABORTED' AND created_at < to_char(now() - make_interval(mins => $1),
                                                       'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
   )
"""

#: forge_turns 的 JSON 文本列 → 反序列化失败时的复位值。
_TURN_JSON_COLUMNS: dict[str, str] = {
    "facts_json": "[]",
    "clarifications_json": "{}",
    "output_json": "[]",
    "summary_json": "{}",
    "usage_json": "{}",
}

_BTREE_INDEXES_SQL = """
SELECT c.oid::regclass::text
  FROM pg_index i
  JOIN pg_class c ON c.oid = i.indexrelid
  JOIN pg_class t ON t.oid = i.indrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_am am ON am.oid = c.relam
 WHERE i.indisvalid AND am.amname = 'btree'
   AND n.nspname = 'public'
   AND t.relkind = 'r'
 ORDER BY 1
"""


async def _abort_orphans(pool: asyncpg.Pool, older_than_minutes: int) -> int:
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(_ORPHAN_TURNS_SQL, older_than_minutes)
        status = await conn.execute(_ORPHAN_SESSIONS_SQL, older_than_minutes)
    return int(status.rsplit(" ", 1)[-1])


async def abort_orphans_after_lock_takeover(pool: asyncpg.Pool) -> int:
    """写锁接管后立即收尾遗留 turn/session（不再等 30 分钟阈值）。"""
    try:
        return await _abort_orphans(pool, 0)
    except Exception:  # noqa: BLE001 - 自愈失败不阻断启动
        return 0


async def _amcheck(pool: asyncpg.Pool) -> tuple[list[str], list[str]]:
    """返回（已完成项, 问题列表）。扩展不可用只记一条，不报错。"""
    repaired: list[str] = []
    issues: list[str] = []
    try:
        await pool.execute("CREATE EXTENSION IF NOT EXISTS amcheck")
    except Exception as exc:  # noqa: BLE001 - 权限/二进制缺失都按不可用处理
        return repaired, [f"amcheck_unavailable:{type(exc).__name__}"]
    try:
        indexes = [str(row["oid"]) for row in await pool.fetch(_BTREE_INDEXES_SQL)]
    except Exception as exc:  # noqa: BLE001
        return repaired, [f"amcheck_list_failed:{type(exc).__name__}"]
    for name in indexes:
        try:
            await pool.fetchval("SELECT bt_index_check($1::regclass, true)", name)
        except Exception as exc:  # noqa: BLE001 - 坏索引可读性由业务查询自行暴露
            issues.append(f"amcheck:{type(exc).__name__}")
            break
    repaired.append(f"amcheck_indexes:{len(indexes)}")
    return repaired, issues


async def _quarantine_bad_json(pool: asyncpg.Pool) -> tuple[int, list[str]]:
    """逐行反序列化；坏行入隔离表并把该列复位，保留其余列。"""
    quarantined = 0
    issues: list[str] = []
    try:
        rows = await pool.fetch(f"SELECT turn_id, {', '.join(_TURN_JSON_COLUMNS)} FROM forge_turns")
    except Exception as exc:  # noqa: BLE001
        return 0, [f"forge_turns:unreadable:{type(exc).__name__}"]

    for row in rows:
        broken: list[str] = []
        for column in _TURN_JSON_COLUMNS:
            try:
                json.loads(row[column])
            except (TypeError, json.JSONDecodeError):
                broken.append(column)
        if not broken:
            continue
        try:
            for column in broken:
                await pool.execute(
                    "INSERT INTO forge_quarantine (table_name, row_json, reason)"
                    " VALUES ('forge_turns', $1, 'row_unreadable')",
                    json.dumps({"turn_id": str(row["turn_id"]), "column": column}),
                )
                await pool.execute(
                    f"UPDATE forge_turns SET {column} = $1 WHERE turn_id = $2",  # noqa: S608 - 列名来自常量表
                    _TURN_JSON_COLUMNS[column],
                    row["turn_id"],
                )
            quarantined += 1
        except Exception as exc:  # noqa: BLE001
            issues.append(f"forge_turns:quarantine_failed:{type(exc).__name__}")
    return quarantined, issues


async def run_startup_safety_check(pool: asyncpg.Pool) -> StartupRepairReport:
    """执行一次启动体检并记录报告；**永不抛异常**。"""
    issues: list[str] = []
    repaired: list[str] = []
    quarantined = 0

    try:
        await init_schema(pool)
    except Exception as exc:  # noqa: BLE001 - 建表失败只报告，让后续查询自行报错
        issues.append(f"schema:{type(exc).__name__}")

    am_repaired, am_issues = await _amcheck(pool)
    repaired.extend(am_repaired)
    issues.extend(am_issues)

    quarantined, row_issues = await _quarantine_bad_json(pool)
    issues.extend(row_issues)

    try:
        orphan_sessions = await _abort_orphans(pool, ORPHAN_TURN_MINUTES)
        if orphan_sessions:
            repaired.append(f"orphan_session:{orphan_sessions}")
    except Exception as exc:  # noqa: BLE001
        issues.append(f"orphan_cleanup:{type(exc).__name__}")

    if quarantined:
        action = ACTION_QUARANTINED
    elif repaired or issues:
        action = ACTION_REPAIRED
    else:
        action = ACTION_OK
    report = StartupRepairReport(
        action=action,
        repaired=tuple(repaired),
        quarantined=quarantined,
        issues=tuple(issues),
    )
    record_report(report)
    if action != ACTION_OK:
        emit(
            "startup.repair",
            action=action,
            repaired=len(repaired),
            quarantined=quarantined,
            issues=len(issues),
        )
    return report


__all__ = ["run_startup_safety_check", "abort_orphans_after_lock_takeover"]
