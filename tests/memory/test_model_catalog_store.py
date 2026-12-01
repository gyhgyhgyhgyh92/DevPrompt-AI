"""模型目录落库测试（PostgreSQL）：写入→读回、复合主键覆盖、损坏数据不崩。"""

from __future__ import annotations

from typing import Any

import pytest

from devprompt_ai.domain.model_catalog.catalog import ModelCatalogItem
from devprompt_ai.memory.pg.model_catalog_store import PgModelCatalogStore


@pytest.fixture()
def store(pg_pool: Any) -> PgModelCatalogStore:
    return PgModelCatalogStore(pg_pool)


def _item(model_id: str, window: int | None = 1_048_576) -> ModelCatalogItem:
    return ModelCatalogItem(
        model_id=model_id,
        label=f"展示 {model_id}",
        max_context_length=window,
        context_window_tiers=(window,) if window else (),
        source="remote",
    )


async def _set_payload(pg_pool: Any, payload: str) -> None:
    await pg_pool.execute("UPDATE model_catalog SET payload_json = $1", payload)


class TestRoundTrip:
    async def test_write_then_read(self, store: PgModelCatalogStore) -> None:
        fetched_at = await store.write("deepseek", "https://api.deepseek.com", [_item("a")])
        assert fetched_at
        items, read_at = await store.read("deepseek", "https://api.deepseek.com")
        assert [i.model_id for i in items] == ["a"]
        assert items[0].max_context_length == 1_048_576
        assert items[0].context_window_tiers == (1_048_576,)
        assert items[0].source == "remote"
        assert read_at == fetched_at

    async def test_survives_new_connection(self, store: PgModelCatalogStore) -> None:
        """落库的意义就是重启不丢——这里用「重新读」近似新进程。"""
        await store.write("deepseek", "u1", [_item("a")])
        assert len((await store.read("deepseek", "u1"))[0]) == 1
        assert [i.model_id for i in (await store.read_all())[("deepseek", "u1")][0]] == ["a"]

    async def test_upsert_replaces_snapshot(self, store: PgModelCatalogStore) -> None:
        await store.write("deepseek", "u1", [_item("a"), _item("b")])
        await store.write("deepseek", "u1", [_item("b")])
        assert [i.model_id for i in (await store.read("deepseek", "u1"))[0]] == ["b"]

    async def test_provider_and_url_are_independent_keys(self, store: PgModelCatalogStore) -> None:
        await store.write("deepseek", "u1", [_item("a")])
        await store.write("zhipu", "u1", [_item("z")])
        await store.write("deepseek", "u2", [_item("c")])
        assert [i.model_id for i in (await store.read("deepseek", "u1"))[0]] == ["a"]
        assert [i.model_id for i in (await store.read("zhipu", "u1"))[0]] == ["z"]
        assert [i.model_id for i in (await store.read("deepseek", "u2"))[0]] == ["c"]

    async def test_unknown_key_returns_empty_without_error(
        self, store: PgModelCatalogStore
    ) -> None:
        assert await store.read("nobody", "nowhere") == ([], None)


class TestRobustness:
    async def test_corrupted_payload_yields_empty(
        self, store: PgModelCatalogStore, pg_pool: Any
    ) -> None:
        await store.write("deepseek", "u1", [_item("a")])
        await _set_payload(pg_pool, "{")
        items, fetched_at = await store.read("deepseek", "u1")
        assert items == []
        assert fetched_at is not None, "时间戳仍可读，便于 UI 提示上次刷新时间"

    async def test_malformed_entries_skipped(
        self, store: PgModelCatalogStore, pg_pool: Any
    ) -> None:
        await store.write("deepseek", "u1", [_item("a")])
        await _set_payload(pg_pool, '[{"model_id": ""}, {"model_id": "ok", "source": "static"}]')
        items, _ = await store.read("deepseek", "u1")
        assert [i.model_id for i in items] == ["ok"]
        assert items[0].source == "static"

    async def test_unknown_window_survives(self, store: PgModelCatalogStore) -> None:
        await store.write("deepseek", "u1", [_item("a", window=None)])
        items, _ = await store.read("deepseek", "u1")
        assert items[0].max_context_length is None
        assert items[0].context_window_tiers == ()


class TestNoSecretsInSchema:
    async def test_table_has_no_key_column(self, store: PgModelCatalogStore, pg_pool: Any) -> None:
        """表结构里绝不能出现 api_key 之类的列（MUST-19）。"""
        await store.write("deepseek", "u1", [_item("a")])
        rows = await pg_pool.fetch(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'model_catalog'"
        )
        assert {str(row["column_name"]) for row in rows} == {
            "provider_key",
            "base_url",
            "payload_json",
            "fetched_at",
        }
