"""启动期孤儿 turn 扫描（PostgreSQL，2026-11-30）。

进程在 agentic 循环里被强杀会留下「turn 停在 AGENTIC / 会话停在活跃态」的组合，
此后 start_turn 会一直拒绝（6001）。这里锁死四条行为：超时收尾、未超时不动、
终态不动、会话版本号自增；另外锁定写锁接管后的立即收尾。
"""

from __future__ import annotations

from typing import Any

from devprompt_ai.memory.pg.startup_safety import (
    abort_orphans_after_lock_takeover,
    run_startup_safety_check,
)


async def _insert_turn(
    pg_pool: Any, *, turn_id: str, session_id: str, state: str, age_minutes: int
) -> None:
    await pg_pool.execute(
        "INSERT INTO forge_turns (turn_id, session_id, turn_index, state, input, created_at)"
        " VALUES ($1, $2, 0, $3, '句子',"
        " to_char(now() - make_interval(mins => $4),"
        '         \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\'))',
        turn_id,
        session_id,
        state,
        age_minutes,
    )


async def _insert_session(pg_pool: Any, *, session_id: str, state: str) -> None:
    await pg_pool.execute(
        "INSERT INTO forge_sessions (session_id, user_id, state, version, payload)"
        " VALUES ($1, 'local', $2, 3, '{}')",
        session_id,
        state,
    )


async def _state_of(pg_pool: Any, table: str, key: str, value: str) -> str:
    row = await pg_pool.fetchval(f"SELECT state FROM {table} WHERE {key} = $1", value)  # noqa: S608
    assert row is not None
    return str(row)


async def test_stale_agentic_turn_is_aborted(pg_pool: Any) -> None:
    await _insert_session(pg_pool, session_id="s-old", state="AGENTIC")
    await _insert_turn(
        pg_pool, turn_id="t-old", session_id="s-old", state="AGENTIC", age_minutes=40
    )

    report = await run_startup_safety_check(pg_pool)

    assert "orphan_session:1" in report.repaired
    assert await _state_of(pg_pool, "forge_turns", "turn_id", "t-old") == "ABORTED"
    assert await _state_of(pg_pool, "forge_sessions", "session_id", "s-old") == "ABORTED"


async def test_fresh_turn_is_left_alone(pg_pool: Any) -> None:
    """一分钟前的 turn 可能正在跑，不能被误杀。"""
    await _insert_session(pg_pool, session_id="s-new", state="AGENTIC")
    await _insert_turn(pg_pool, turn_id="t-new", session_id="s-new", state="AGENTIC", age_minutes=1)

    await run_startup_safety_check(pg_pool)

    assert await _state_of(pg_pool, "forge_turns", "turn_id", "t-new") == "AGENTIC"
    assert await _state_of(pg_pool, "forge_sessions", "session_id", "s-new") == "AGENTIC"


async def test_terminal_turn_is_untouched(pg_pool: Any) -> None:
    await _insert_session(pg_pool, session_id="s-done", state="DONE")
    await _insert_turn(pg_pool, turn_id="t-done", session_id="s-done", state="DONE", age_minutes=90)

    await run_startup_safety_check(pg_pool)

    assert await _state_of(pg_pool, "forge_turns", "turn_id", "t-done") == "DONE"
    assert await _state_of(pg_pool, "forge_sessions", "session_id", "s-done") == "DONE"


async def test_session_version_bumps_so_later_cas_does_not_conflict(pg_pool: Any) -> None:
    await _insert_session(pg_pool, session_id="s-bump", state="GENERATING")
    await _insert_turn(pg_pool, turn_id="t-bump", session_id="s-bump", state="INIT", age_minutes=45)

    await run_startup_safety_check(pg_pool)

    row = await pg_pool.fetchrow(
        "SELECT state, version FROM forge_sessions WHERE session_id = 's-bump'"
    )
    assert row is not None
    assert row["state"] == "ABORTED"
    assert row["version"] == 4  # 原 version 3 + 1


async def test_asking_session_is_not_treated_as_orphan(pg_pool: Any) -> None:
    """ASKING 是等用户，不是执行中：即便 turn 很旧也不能收尾会话。"""
    await _insert_session(pg_pool, session_id="s-ask", state="ASKING")
    await _insert_turn(pg_pool, turn_id="t-ask", session_id="s-ask", state="INIT", age_minutes=120)

    report = await run_startup_safety_check(pg_pool)

    assert "orphan_session:1" not in report.repaired
    assert await _state_of(pg_pool, "forge_sessions", "session_id", "s-ask") == "ASKING"


async def test_lock_takeover_aborts_fresh_turn_immediately(pg_pool: Any) -> None:
    """写锁接管后 5 分钟前的崩溃 turn 也必须立即收尾，不等 30 分钟兜底。"""
    await _insert_session(pg_pool, session_id="s-crash", state="AGENTIC")
    await _insert_turn(
        pg_pool, turn_id="t-crash", session_id="s-crash", state="AGENTIC", age_minutes=5
    )

    assert await abort_orphans_after_lock_takeover(pg_pool) == 1
    assert await _state_of(pg_pool, "forge_turns", "turn_id", "t-crash") == "ABORTED"
    assert await _state_of(pg_pool, "forge_sessions", "session_id", "s-crash") == "ABORTED"


async def test_lock_takeover_leaves_waiting_session_untouched(pg_pool: Any) -> None:
    """立即收尾只针对执行中状态，等用户态不能被误杀。"""
    await _insert_session(pg_pool, session_id="s-wait", state="ASKING")
    await _insert_turn(pg_pool, turn_id="t-wait", session_id="s-wait", state="INIT", age_minutes=5)

    assert await abort_orphans_after_lock_takeover(pg_pool) == 0
    assert await _state_of(pg_pool, "forge_sessions", "session_id", "s-wait") == "ASKING"
