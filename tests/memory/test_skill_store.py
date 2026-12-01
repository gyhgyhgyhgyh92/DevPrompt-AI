"""自定义技能 CRUD（PostgreSQL）。"""

from __future__ import annotations

from typing import Any

from devprompt_ai.memory.pg.skill_store import PgSkillStore


async def test_create_update_delete(pg_pool: Any) -> None:
    store = PgSkillStore(pg_pool)

    created = await store.upsert(
        name="接口规范", description="统一返回结构", body="正文", domains=["code"]
    )
    assert created.meta.source == "custom"
    rows = await store.list_all()
    assert len(rows) == 1 and rows[0].meta.name == "接口规范"

    updated = await store.upsert(
        name="接口规范", description="改过", body="新正文", skill_id=created.meta.skill_id
    )
    assert updated.meta.skill_id == created.meta.skill_id
    rows = await store.list_all()
    assert rows[0].meta.description == "改过"

    assert await store.delete(created.meta.skill_id) is True
    assert await store.list_all() == []


async def test_disabled_skill_kept_but_marked(pg_pool: Any) -> None:
    store = PgSkillStore(pg_pool)
    await store.upsert(name="停用项", enabled=False)
    rows = await store.list_all()
    assert rows[0].meta.enabled is False
