"""启动自愈测试（PostgreSQL 版，2026-11-30）。

覆盖三类场景：健康库零隔离、坏 JSON 行入隔离表、孤儿 turn/session 收尾，
外加 amcheck 不可用不阻断与「永不抛异常」。

与 SQLite 版的差异：不再有 integrity_check / 文件级损坏（页校验归 PG 自身），
健康库也不再断言「零写入」——首次体检会 CREATE EXTENSION，文件 mtime 语义不适用。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from devprompt_ai.domain.startup_report import (
    ACTION_OK,
    ACTION_QUARANTINED,
    StartupRepairReport,
    latest_report,
    reset_report,
)
from devprompt_ai.memory.pg import startup_safety
from devprompt_ai.memory.pg.startup_safety import (
    abort_orphans_after_lock_takeover,
    run_startup_safety_check,
)

_OLD_TS = "2000-01-01T00:00:00.000Z"


@pytest.fixture(autouse=True)
def _clear_report() -> Iterator[None]:
    """进程级状态必须隔离，否则用例间串味。"""
    reset_report()
    yield
    reset_report()


async def _seed_turn(
    pg_pool: Any, turn_id: str, *, facts_json: str, created_at: str | None = None
) -> None:
    if created_at is None:
        await pg_pool.execute(
            "INSERT INTO forge_turns (turn_id, session_id, turn_index, state, input, facts_json)"
            " VALUES ($1, 's-1', 0, 'DONE', 'hi', $2)",
            turn_id,
            facts_json,
        )
        return
    await pg_pool.execute(
        "INSERT INTO forge_turns (turn_id, session_id, turn_index, state, input, facts_json,"
        " created_at) VALUES ($1, 's-1', 0, 'INIT', 'hi', '[]', $2)",
        turn_id,
        created_at,
    )


async def test_records_report_for_health_to_read(pg_pool) -> None:  # type: ignore[no-untyped-def]
    await run_startup_safety_check(pg_pool)
    # 体检总会记下 amcheck 结果（可用则计索引数，不可用则记 issue），故不会是 OK。
    assert latest_report().action != ACTION_OK


async def test_healthy_db_has_no_quarantine_and_no_orphans(pg_pool) -> None:  # type: ignore[no-untyped-def]
    report = await run_startup_safety_check(pg_pool)

    assert report.quarantined == 0
    assert int(await pg_pool.fetchval("SELECT COUNT(*) FROM forge_quarantine") or 0) == 0
    assert not any(item.startswith("orphan_session:") for item in report.repaired)


async def test_bad_json_row_is_quarantined_and_reset(pg_pool) -> None:  # type: ignore[no-untyped-def]
    await _seed_turn(pg_pool, "t-bad", facts_json="{'leak': 'sk-secret-value'}")

    report = await run_startup_safety_check(pg_pool)

    assert report.action == ACTION_QUARANTINED
    assert report.quarantined >= 1
    rows = await pg_pool.fetch(
        "SELECT table_name, row_json, reason FROM forge_quarantine"
    )
    assert any(row["table_name"] == "forge_turns" for row in rows)
    assert all(row["reason"] == "row_unreadable" for row in rows)
    # MUST-19：报告与隔离记录都不得带出读不出的原始内容，只记 turn_id/列名。
    blob = " ".join(report.issues) + " ".join(report.repaired)
    assert "sk-secret-value" not in blob
    assert "sk-secret-value" not in str([row["row_json"] for row in rows])
    assert any("t-bad" in str(row["row_json"]) for row in rows)
    # 坏列被复位为默认值，其余行保留。
    reset = await pg_pool.fetchval("SELECT facts_json FROM forge_turns WHERE turn_id = 't-bad'")
    assert reset == "[]"


async def test_orphan_turn_and_session_are_aborted(pg_pool) -> None:  # type: ignore[no-untyped-def]
    await pg_pool.execute(
        "INSERT INTO forge_sessions (session_id, user_id, state, payload)"
        " VALUES ('s-orphan', 'local', 'AGENTIC', '{}')"
    )
    await pg_pool.execute(
        "INSERT INTO forge_turns (turn_id, session_id, turn_index, state, input, created_at)"
        " VALUES ('t-orphan', 's-orphan', 0, 'INIT', 'hi', $1)",
        _OLD_TS,
    )

    report = await run_startup_safety_check(pg_pool)

    assert await pg_pool.fetchval(
        "SELECT state FROM forge_turns WHERE turn_id = 't-orphan'"
    ) == "ABORTED"
    state, version = await pg_pool.fetchrow(
        "SELECT state, version FROM forge_sessions WHERE session_id = 's-orphan'"
    )
    assert state == "ABORTED"
    assert version == 1
    assert any(item == "orphan_session:1" for item in report.repaired)


async def test_abort_orphans_after_lock_takeover_ignores_age(pg_pool) -> None:  # type: ignore[no-untyped-def]
    """锁接管后立刻收尾，即便行是刚写入的（不再等 30 分钟阈值）。"""
    await pg_pool.execute(
        "INSERT INTO forge_sessions (session_id, user_id, state, payload)"
        " VALUES ('s-fresh', 'local', 'AGENTIC', '{}')"
    )
    await pg_pool.execute(
        "INSERT INTO forge_turns (turn_id, session_id, turn_index, state, input)"
        " VALUES ('t-fresh', 's-fresh', 0, 'INIT', 'hi')"
    )

    aborted = await abort_orphans_after_lock_takeover(pg_pool)

    assert aborted >= 1
    assert await pg_pool.fetchval(
        "SELECT state FROM forge_turns WHERE turn_id = 't-fresh'"
    ) == "ABORTED"
    assert await pg_pool.fetchval(
        "SELECT state FROM forge_sessions WHERE session_id = 's-fresh'"
    ) == "ABORTED"


async def test_amcheck_unavailable_does_not_block(
    pg_pool, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    async def _unavailable(_pool: Any) -> tuple[list[str], list[str]]:
        return [], ["amcheck_unavailable:RuntimeError"]

    monkeypatch.setattr(startup_safety, "_amcheck", _unavailable)
    await _seed_turn(pg_pool, "t-bad", facts_json="not-json")

    report = await run_startup_safety_check(pg_pool)

    assert any(issue.startswith("amcheck_unavailable") for issue in report.issues)
    # 扩展不可用只记一条 issue，后续隔离照常执行。
    assert report.quarantined >= 1


class _BrokenPool:
    """所有入口都抛异常的连接池替身：验证体检失败不阻断启动。"""

    def acquire(self) -> Any:
        raise RuntimeError("pg down")

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("pg down")

    async def fetch(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("pg down")

    async def fetchrow(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("pg down")

    async def fetchval(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("pg down")


async def test_broken_pool_returns_report_without_raising() -> None:
    report = await run_startup_safety_check(_BrokenPool())  # type: ignore[arg-type]

    assert isinstance(report, StartupRepairReport)
    assert report.action != ACTION_OK
    assert report.issues


class TestReportShape:
    def test_summary_reports_counts_not_names(self) -> None:
        """摘要只给数量与分类——表名属于内部结构，无须暴露给 health 消费方。"""
        report = StartupRepairReport(action="repaired", repaired=("forge_sessions", "app_settings"))
        assert "2" in report.summary()
        assert "forge_sessions" not in report.summary()

    def test_ok_summary_is_short(self) -> None:
        assert StartupRepairReport().summary() == "存储结构完整，无需修复"
