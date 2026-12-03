"""F-501 L1 会话存储（PostgreSQL，2026-11-30）：CAS 乐观锁写入（MUST-11）。

与 SQLite 版的语义差异只有一处，且是修正：``save()`` 现在会刷新 ``updated_at``。
SQLite 版的 UPDATE 从不改这一列，导致 ``list_recent`` 声称的「updated_at 倒序」
实际退化为「创建时间倒序」——行为与字段名、与文档都不符。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import asyncpg

from devprompt_ai.domain.models import FlowSession, SessionSummary
from devprompt_ai.memory.pg.schema import NOW_SQL, init_schema


def _norm(path: object) -> str:
    return os.path.normcase(str(path or ""))


class PgSessionStore:
    """``SessionStore`` 的 PostgreSQL 实现；一条语句一个隐式事务。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def create(self, session: FlowSession) -> None:
        await self._pool.execute(
            "INSERT INTO forge_sessions (session_id, user_id, state, version, payload)"
            " VALUES ($1, $2, $3, $4, $5)",
            session.session_id,
            session.user_id,
            session.state,
            session.version,
            json.dumps(session.data, ensure_ascii=False),
        )

    async def load(self, session_id: str) -> FlowSession | None:
        row = await self._pool.fetchrow(
            "SELECT user_id, state, version, payload FROM forge_sessions WHERE session_id = $1",
            session_id,
        )
        if row is None:
            return None
        return FlowSession(
            session_id=session_id,
            user_id=str(row["user_id"]),
            state=str(row["state"]),
            version=int(row["version"]),
            data=json.loads(row["payload"]),
        )

    async def save(self, session: FlowSession) -> bool:
        version = await self._pool.fetchval(
            "UPDATE forge_sessions SET state = $1, version = version + 1, payload = $2,"
            f" updated_at = {NOW_SQL}"
            " WHERE session_id = $3 AND version = $4 RETURNING version",
            session.state,
            json.dumps(session.data, ensure_ascii=False),
            session.session_id,
            session.version,
        )
        if version is None:
            return False
        session.version = int(version)
        return True

    async def list_recent(
        self, user_id: str, *, limit: int = 50, offset: int = 0
    ) -> list[SessionSummary]:
        """GET /history 数据源：pinned 优先 + updated_at 倒序；脱敏——payload 仅取路径/名/标题。"""
        rows = await self._pool.fetch(
            "SELECT session_id, state, payload, updated_at FROM forge_sessions WHERE user_id = $1",
            user_id,
        )
        out: list[SessionSummary] = []
        for row in rows:
            try:
                payload = json.loads(row["payload"])
            except json.JSONDecodeError:
                payload = {}
            project_root = str(payload.get("project_root", ""))
            custom = payload.get("custom_title")
            title = str(custom) if custom else str(payload.get("sentence", "")).strip()[:40]
            out.append(
                SessionSummary(
                    session_id=str(row["session_id"]),
                    state=str(row["state"]),
                    project=Path(project_root).name,
                    updated_at=str(row["updated_at"]),
                    title=title,
                    pinned=bool(payload.get("pinned", False)),
                    project_root=project_root,
                )
            )
        # 置顶优先 + updated_at 倒序；会话量小（本地工具），排序后再分页，
        # 避免 SQL 先行截断把置顶项丢出 limit。
        out.sort(key=lambda s: (s.pinned, s.updated_at), reverse=True)
        return out[offset : offset + limit]

    async def delete(self, session_id: str) -> bool:
        status = await self._pool.execute(
            "DELETE FROM forge_sessions WHERE session_id = $1", session_id
        )
        return bool(status.endswith(" 1"))

    async def delete_by_project(self, user_id: str, project_root: str) -> int:
        """项目级批量删除：先走表达式索引精确匹配，未命中再全表归一化比对。

        Windows 的大小写与路径分隔符差异会让精确匹配漏掉历史行，与 SQLite 版
        保持同一兜底策略——只改查法，不改判定。
        """
        if project_root.strip() == "":
            return 0

        rows = await self._pool.fetch(
            "SELECT session_id FROM forge_sessions"
            " WHERE user_id = $1 AND payload->>'project_root' = $2",
            user_id,
            project_root,
        )
        ids = [str(r["session_id"]) for r in rows]
        if not ids:
            target = _norm(project_root)
            all_rows = await self._pool.fetch(
                "SELECT session_id, payload FROM forge_sessions WHERE user_id = $1", user_id
            )
            for row in all_rows:
                try:
                    payload = json.loads(row["payload"])
                except json.JSONDecodeError:
                    continue
                if _norm(payload.get("project_root")) == target:
                    ids.append(str(row["session_id"]))
        if not ids:
            return 0
        status = await self._pool.execute(
            "DELETE FROM forge_sessions WHERE session_id = ANY($1::text[])", ids
        )
        return int(status.rsplit(" ", 1)[-1])
