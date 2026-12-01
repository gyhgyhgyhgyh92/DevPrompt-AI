"""工件存储（PostgreSQL，2026-11-30）：被压缩丢弃的历史段与工具全量输出。

内容可能含用户原句与代码正文，只落本地库、只在显式回读时取出；
**禁止**把 content 写入日志或 API 错误响应。

当前无生产消费方（业主 2026-11-08 裁定维持单测覆盖、不接线），移植只为保持
契约与测试有效。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import asyncpg

from devprompt_ai.memory.pg.schema import init_schema


class PgArtifactStore:
    """``ArtifactStore`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def put(
        self,
        content: str,
        *,
        kind: str,
        session_id: str = "",
        run_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> str:
        artifact_id = uuid.uuid4().hex
        await self._pool.execute(
            "INSERT INTO artifacts (artifact_id, session_id, run_id, kind, content, meta_json)"
            " VALUES ($1, $2, $3, $4, $5, $6)",
            artifact_id,
            session_id,
            run_id,
            kind,
            content,
            json.dumps(meta or {}, ensure_ascii=False),
        )
        return artifact_id

    async def get(self, artifact_id: str) -> str | None:
        content = await self._pool.fetchval(
            "SELECT content FROM artifacts WHERE artifact_id = $1", artifact_id
        )
        return str(content) if content is not None else None

    async def get_meta(self, artifact_id: str) -> dict[str, Any] | None:
        raw = await self._pool.fetchval(
            "SELECT meta_json FROM artifacts WHERE artifact_id = $1", artifact_id
        )
        if raw is None:
            return None
        try:
            data = json.loads(str(raw))
        except (TypeError, json.JSONDecodeError):
            data = {}
        return data if isinstance(data, dict) else {}
