"""旧 SQLite → PostgreSQL 迁移验证（2026-11-30）。

在临时目录造一个最小旧库（原生 sqlite3 建表），迁到 pg_pool 后校验：
行数一致、内容可读、自增序列已推进、旧库改名 ``.migrated``。
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from devprompt_ai.memory.pg.migrate_from_sqlite import migrate_from_sqlite

_TS = "2026-01-01T00:00:00.000Z"

#: 只造迁移会读到的最小列集（与 migrate_from_sqlite._TABLES 对齐）。
_LEGACY_SCHEMA = """
CREATE TABLE forge_sessions (
  session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, state TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 0, payload TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE forge_turns (
  turn_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, turn_index INTEGER NOT NULL,
  state TEXT NOT NULL, input TEXT NOT NULL, facts_json TEXT NOT NULL DEFAULT '[]',
  clarifications_json TEXT NOT NULL DEFAULT '{}', output_json TEXT NOT NULL DEFAULT '[]',
  summary_json TEXT NOT NULL DEFAULT '{}', usage_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE TABLE runs (
  run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, turn_index INTEGER NOT NULL,
  status TEXT NOT NULL, stop_reason TEXT NOT NULL DEFAULT '',
  request_id TEXT NOT NULL DEFAULT '', model_id TEXT NOT NULL DEFAULT '',
  error_code INTEGER, error_message TEXT NOT NULL DEFAULT '',
  started_at TEXT NOT NULL DEFAULT '', ended_at TEXT,
  snapshot_json TEXT NOT NULL DEFAULT '{}', applied_ops TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE token_ledger (
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT NOT NULL DEFAULT '',
  turn_index INTEGER NOT NULL DEFAULT 0, model_id TEXT NOT NULL DEFAULT '',
  prompt_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0,
  cached_tokens INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE skills (
  skill_id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '', domains TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""

_LEGACY_ROWS = f"""
INSERT INTO forge_sessions VALUES ('s-old', 'local', 'DONE', 0, '{{"sentence": "旧句"}}', '{_TS}');
INSERT INTO forge_turns (turn_id, session_id, turn_index, state, input, created_at)
  VALUES ('t-old', 's-old', 0, 'DONE', 'hi', '{_TS}');
INSERT INTO runs (run_id, session_id, turn_index, status) VALUES ('old-run', 's-old', 0, 'done');
INSERT INTO token_ledger (id, session_id) VALUES (1, 's-old');
INSERT INTO skills VALUES ('sk-1', 'demo', '', '', '', 1, '{_TS}', '{_TS}');
"""


def _make_legacy_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(_LEGACY_SCHEMA + _LEGACY_ROWS)
        conn.commit()
    finally:
        conn.close()


async def test_migrates_rows_to_pg_and_renames_old_db(pg_pool, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    db = tmp_path / "devprompt.db"
    _make_legacy_db(db)

    report = await migrate_from_sqlite(pg_pool, str(db))

    assert report.ok, report.skipped
    assert report.renamed_to == f"{db}.migrated"
    assert not db.exists(), "旧库应改名而非删除"
    assert await asyncio.to_thread(Path(report.renamed_to).exists)

    expected = {
        "forge_sessions": 1,
        "forge_turns": 1,
        "runs": 1,
        "token_ledger": 1,
        "skills": 1,
    }
    assert report.migrated == expected
    for table, count in expected.items():
        rows = await pg_pool.fetchval(f'SELECT COUNT(*) FROM "{table}"')  # noqa: S608 - 常量表名
        assert int(rows or 0) == count

    # 内容可读：JSON 原样进 jsonb，0/1 转 BOOLEAN。
    assert (
        await pg_pool.fetchval(
            "SELECT payload->>'sentence' FROM forge_sessions WHERE session_id = 's-old'"
        )
        == "旧句"
    )
    assert await pg_pool.fetchval("SELECT status FROM runs WHERE run_id = 'old-run'") == "done"
    assert await pg_pool.fetchval("SELECT enabled FROM skills WHERE skill_id = 'sk-1'") is True

    # 显式写入 id 后序列必须推进：否则下一次 INSERT 会撞 1 号主键。
    await pg_pool.execute("INSERT INTO token_ledger (session_id) VALUES ('s-new')")
    assert int(await pg_pool.fetchval("SELECT COUNT(*) FROM token_ledger") or 0) == 2

    # 旧库已改名，重复迁移按「不存在」跳过。
    again = await migrate_from_sqlite(pg_pool, str(db))
    assert again.skipped == "absent"
    assert not again.ok


async def test_absent_db_is_skipped(pg_pool, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    report = await migrate_from_sqlite(pg_pool, str(tmp_path / "missing.db"))

    assert report.skipped == "absent"
    assert not report.ok
    assert report.migrated == {}
