"""自定义 Skill 存储（PostgreSQL，2026-11-30）：只有用户界面新建的技能落库。

目录型技能不进表——它们以文件为真源，扫描结果只读，避免两处真源漂移。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import asyncpg

from devprompt_ai.domain.skills.models import Skill, SkillMeta
from devprompt_ai.memory.pg.schema import init_schema


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class PgSkillStore:
    """``SkillStore`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def list_all(self) -> list[Skill]:
        rows = await self._pool.fetch(
            "SELECT skill_id, name, description, body, domains, enabled FROM skills ORDER BY name"
        )
        return [
            Skill(
                meta=SkillMeta(
                    name=str(row["name"]),
                    description=str(row["description"]),
                    source="custom",
                    domains=tuple(item for item in str(row["domains"]).split(",") if item.strip()),
                    skill_id=str(row["skill_id"]),
                    enabled=bool(row["enabled"]),
                ),
                body=str(row["body"]),
            )
            for row in rows
        ]

    async def upsert(
        self,
        *,
        name: str,
        description: str = "",
        body: str = "",
        domains: list[str] | None = None,
        enabled: bool = True,
        skill_id: str = "",
    ) -> Skill:
        sid = skill_id.strip() or uuid.uuid4().hex
        domains_text = ",".join(item.strip() for item in (domains or []) if item.strip())
        now = _now()
        await self._pool.execute(
            "INSERT INTO skills (skill_id, name, description, body, domains, enabled,"
            " created_at, updated_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)"
            " ON CONFLICT (skill_id) DO UPDATE SET name = excluded.name,"
            " description = excluded.description, body = excluded.body,"
            " domains = excluded.domains, enabled = excluded.enabled,"
            " updated_at = excluded.updated_at",
            sid,
            name.strip(),
            description,
            body,
            domains_text,
            enabled,
            now,
            now,
        )
        return Skill(
            meta=SkillMeta(
                name=name.strip(),
                description=description,
                source="custom",
                domains=tuple(item for item in domains_text.split(",") if item),
                skill_id=sid,
                enabled=enabled,
            ),
            body=body,
        )

    async def delete(self, skill_id: str) -> bool:
        status = await self._pool.execute("DELETE FROM skills WHERE skill_id = $1", skill_id)
        return bool(status.endswith(" 1"))

    async def get(self, skill_id: str) -> dict[str, Any] | None:
        row = await self._pool.fetchrow(
            "SELECT skill_id, name, description, body, domains, enabled"
            " FROM skills WHERE skill_id = $1",
            skill_id,
        )
        if row is None:
            return None
        return {
            "skill_id": str(row["skill_id"]),
            "name": str(row["name"]),
            "description": str(row["description"]),
            "body": str(row["body"]),
            "domains": [item for item in str(row["domains"]).split(",") if item],
            "enabled": bool(row["enabled"]),
        }
