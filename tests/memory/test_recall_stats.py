"""召回统计（PostgreSQL）：累加、按问法去重、失败降级。"""

from __future__ import annotations

from typing import Any

from devprompt_ai.memory.pg.recall_stats import PgRecallStats, query_hash


def test_query_hash_ignores_whitespace_and_case() -> None:
    assert query_hash("Add  Button") == query_hash(" add button ")


async def test_record_accumulates_hits_and_distinct_queries(pg_pool: Any) -> None:
    stats = PgRecallStats(pg_pool)
    await stats.record("bank-a", "问题一", ["m1", "m2"])
    await stats.record("bank-a", "问题一", ["m1"])
    await stats.record("bank-a", "问题二", ["m1"])

    loaded = await stats.load("bank-a")
    assert loaded["m1"] == (3, 2)  # 命中 3 次、2 种问法
    assert loaded["m2"] == (1, 1)


async def test_load_is_scoped_to_bank(pg_pool: Any) -> None:
    stats = PgRecallStats(pg_pool)
    await stats.record("bank-a", "问题", ["m1"])
    await stats.record("bank-b", "问题", ["m2"])

    assert set(await stats.load("bank-a")) == {"m1"}
    assert set(await stats.load("bank-b")) == {"m2"}


async def test_record_without_ids_is_noop(pg_pool: Any) -> None:
    stats = PgRecallStats(pg_pool)
    await stats.record("bank-a", "问题", [])
    await stats.record("bank-a", "问题", ["", ""])
    assert await stats.load("bank-a") == {}


async def test_load_degrades_when_table_missing() -> None:
    class BrokenPool:
        async def fetch(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("no such table")

        async def executemany(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("no such table")

    stats = PgRecallStats(BrokenPool())
    await stats.record("bank-a", "问题", ["m1"])  # 不得抛出
    assert await stats.load("bank-a") == {}
