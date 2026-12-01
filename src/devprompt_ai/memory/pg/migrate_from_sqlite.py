"""SQLite → PostgreSQL 一次性迁移（2026-11-30）。

只读打开旧库（``mode=ro``），逐表复制到 PG；``project_notes`` 不建表，
逐行 retain 进 Hindsight（``operation_id`` 由候选内容派生，重复执行天然幂等）。

完成判据：每张表的目标行数不少于源行数，且 project_notes 全部写入（或源表为空 /
记忆引擎可用）。通过后旧库改名 ``.migrated``——改名而非删除，留作回滚取证。
失败不阻断启动：旧库原样保留，下次启动重试。
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field

import asyncpg

from devprompt_ai.domain.memory.ports import MemoryPort
from devprompt_ai.domain.models import ProjectNote

#: 表 → 列（顺序与 PG 表一致）。``skills.enabled`` 的 0/1 → BOOLEAN 单独处理。
_TABLES: dict[str, tuple[str, ...]] = {
    "forge_sessions": ("session_id", "user_id", "state", "version", "payload", "updated_at"),
    "forge_turns": (
        "turn_id",
        "session_id",
        "turn_index",
        "state",
        "input",
        "facts_json",
        "clarifications_json",
        "output_json",
        "summary_json",
        "usage_json",
        "created_at",
    ),
    "forge_quarantine": ("table_name", "row_json", "reason", "created_at"),
    "model_catalog": ("provider_key", "base_url", "payload_json", "fetched_at"),
    "runs": (
        "run_id",
        "session_id",
        "turn_index",
        "status",
        "stop_reason",
        "request_id",
        "model_id",
        "error_code",
        "error_message",
        "started_at",
        "ended_at",
        "snapshot_json",
        "applied_ops",
    ),
    "run_events": ("session_id", "seq", "run_id", "type", "payload", "created_at", "checksum"),
    "interventions": (
        "request_id",
        "session_id",
        "run_id",
        "kind",
        "payload",
        "status",
        "decision",
        "answer",
        "created_at",
        "resolved_at",
    ),
    "artifacts": (
        "artifact_id",
        "session_id",
        "run_id",
        "kind",
        "content",
        "meta_json",
        "created_at",
    ),
    "repo_symbols": (
        "project_root",
        "path",
        "symbol",
        "kind",
        "line",
        "end_line",
        "signature",
    ),
    "repo_edges": (
        "project_root",
        "src_path",
        "dst_path",
        "kind",
        "symbol",
        "weight",
        "updated_at",
    ),
    "routing_stats": (
        "model_id",
        "task_kind",
        "attempts",
        "successes",
        "total_latency_ms",
        "updated_at",
    ),
    "token_ledger": (
        "id",
        "session_id",
        "run_id",
        "turn_index",
        "model_id",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "created_at",
    ),
    "skills": (
        "skill_id",
        "name",
        "description",
        "body",
        "domains",
        "enabled",
        "created_at",
        "updated_at",
    ),
    "trace_events": (
        "trace_id",
        "seq",
        "event_id",
        "session_id",
        "turn_id",
        "turn_index",
        "run_id",
        "parent_id",
        "kind",
        "name",
        "status",
        "started_at",
        "ended_at",
        "duration_ms",
        "input_json",
        "output_json",
        "error_json",
        "attributes_json",
        "schema_version",
    ),
    "metrics_alerts": (
        "alert_id",
        "rule_id",
        "severity",
        "status",
        "scope_kind",
        "scope_key",
        "metric",
        "observed",
        "threshold",
        "message",
        "first_seen_at",
        "last_seen_at",
        "resolved_at",
        "cooldown_until",
        "schema_version",
    ),
    "replay_runs": (
        "run_id",
        "mode",
        "status",
        "left_trace_id",
        "right_trace_id",
        "matched_nodes",
        "mismatched_nodes",
        "missing_nodes",
        "result_json",
        "error_json",
        "created_at",
        "ended_at",
        "schema_version",
    ),
    "replay_nodes": (
        "run_id",
        "seq",
        "kind",
        "name",
        "match",
        "expected_json",
        "actual_json",
        "diff_json",
    ),
}

#: 需要把 SQLite 0/1 转成 BOOLEAN 的列。
_BOOL_COLUMNS = {("skills", "enabled"), ("replay_nodes", "match")}


@dataclass(frozen=True, slots=True)
class MigrationReport:
    migrated: dict[str, int] = field(default_factory=dict)
    notes: int = 0
    skipped: str = ""
    renamed_to: str = ""

    @property
    def ok(self) -> bool:
        return not self.skipped


def _quote(columns: tuple[str, ...]) -> str:
    return ", ".join(f'"{column}"' for column in columns)


async def _copy_table(conn: sqlite3.Connection, pool: asyncpg.Pool, table: str) -> int:
    columns = _TABLES[table]
    try:
        rows = conn.execute(f'SELECT {_quote(columns)} FROM "{table}"').fetchall()
    except sqlite3.DatabaseError:
        return 0
    if not rows:
        return 0
    placeholders = ", ".join(f"${index}" for index in range(1, len(columns) + 1))
    sql = (
        f'INSERT INTO "{table}" ({_quote(columns)}) VALUES ({placeholders})'
        " ON CONFLICT DO NOTHING"
    )
    copied = 0
    for row in rows:
        values = []
        for column, value in zip(columns, row, strict=True):
            values.append(bool(value) if (table, column) in _BOOL_COLUMNS else value)
        try:
            await pool.execute(sql, *values)
            copied += 1
        except Exception:  # noqa: BLE001 - 单行失败不阻断整表，最终以行数校验兜底
            continue
    return copied


async def _copy_notes(conn: sqlite3.Connection, memory: MemoryPort | None) -> tuple[int, int]:
    """返回 (源行数, 已写入行数)；无记忆引擎时返回 (源行数, 0)。"""
    try:
        rows = conn.execute(
            "SELECT project_root, kind, key, value, confidence, source FROM project_notes"
            " WHERE superseded_by IS NULL"
        ).fetchall()
    except sqlite3.DatabaseError:
        return 0, 0
    if not rows or memory is None:
        return len(rows), 0

    from devprompt_ai.harness.memory_notes import MemoryProjectNotes

    notes = MemoryProjectNotes(memory)
    written = 0
    for row in rows:
        project_root, kind, key, value, confidence, source = row
        await notes.upsert(
            ProjectNote(
                project_root=str(project_root),
                kind=str(kind),
                key=str(key),
                value=str(value),
                confidence=float(confidence or 0.5),
                source=str(source or "auto"),
            )
        )
        written += 1
    return len(rows), written


def _table_count(conn: sqlite3.Connection, table: str) -> int:
    try:
        row = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
    except sqlite3.DatabaseError:
        return 0
    return int(row[0]) if row else 0


async def _pg_count(pool: asyncpg.Pool, table: str) -> int:
    value = await pool.fetchval(f'SELECT COUNT(*) FROM "{table}"')  # noqa: S608 - 表名来自常量
    return int(value or 0)


def _existing_db(db_path: str) -> str | None:
    """同步解析旧库路径（展开 ~ / 判断存在）；异步函数里不直接做文件系统调用。"""
    path = os.path.expanduser(db_path)
    return path if os.path.exists(path) else None


def _rename_db(path: str) -> str:
    """改名并返回新路径；失败抛 OSError 由调用方兜底。"""
    renamed = f"{path}.migrated"
    os.replace(path, renamed)
    return renamed


async def migrate_from_sqlite(
    pool: asyncpg.Pool, db_path: str, memory: MemoryPort | None = None
) -> MigrationReport:
    """执行迁移；旧库不存在时返回 ``skipped='absent'``。"""
    path = _existing_db(db_path)
    if path is None:
        return MigrationReport(skipped="absent")

    uri = f"file:{path.replace(os.sep, '/')}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error:
        return MigrationReport(skipped="unreadable")

    migrated: dict[str, int] = {}
    try:
        for table in _TABLES:
            source = _table_count(conn, table)
            if source == 0:
                continue
            await _copy_table(conn, pool, table)
            target = await _pg_count(pool, table)
            if target < source:
                return MigrationReport(migrated=migrated, skipped=f"verify:{table}")
            migrated[table] = target
            if table == "token_ledger":
                # 显式写入自增 id 后必须把序列推到最大值，否则后续 INSERT 撞主键。
                await pool.execute(
                    "SELECT setval(pg_get_serial_sequence('token_ledger', 'id'),"
                    " COALESCE((SELECT MAX(id) FROM token_ledger), 1))"
                )

        note_rows, notes_written = await _copy_notes(conn, memory)
        if note_rows and notes_written < note_rows:
            # 记忆引擎不可用时**不删旧库**：notes 是原始资产，改名会永久失去入口。
            return MigrationReport(
                migrated=migrated, notes=notes_written, skipped="notes_without_memory"
            )
    finally:
        conn.close()

    try:
        renamed = _rename_db(path)
    except OSError:
        return MigrationReport(migrated=migrated, notes=notes_written, skipped="rename_failed")
    return MigrationReport(migrated=migrated, notes=notes_written, renamed_to=renamed)


async def auto_migrate(
    pool: asyncpg.Pool, data_dir: str, memory: MemoryPort | None
) -> MigrationReport:
    """启动时自动迁移：只处理数据目录下的 ``devprompt.db``。"""
    return await migrate_from_sqlite(pool, os.path.join(data_dir, "devprompt.db"), memory)
