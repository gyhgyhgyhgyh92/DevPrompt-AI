"""仓库符号图存储（PostgreSQL，2026-11-30）：符号、边与反向依赖。

写入按文件整体替换（同一文件的旧符号/边先删后插），避免增量合并出脏数据。
反向查询用 BFS，默认 3 跳——超过 3 跳的「影响」噪声大于信号。

与原实现的差异：BFS 的「多值 IN」改用 ``= ANY($2::text[])``，不再按跳数动态拼
占位符（原写法虽然安全，但每层都要重建 SQL 文本）。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import asyncpg

from devprompt_ai.domain.retrieval.physarum import reinforce
from devprompt_ai.memory.pg.schema import init_schema

#: 符号定义：(name, kind, line, end_line, signature)
SymbolRow = tuple[str, str, int, int, str]
#: 边：(dst_path, kind, symbol)
EdgeRow = tuple[str, str, str]


def _now_iso() -> str:
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _hours_since(timestamp: str, now: datetime) -> float:
    """距上次访问的小时数；时间戳损坏按 0（不衰减）处理。"""
    try:
        last = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return max(0.0, (now - last).total_seconds() / 3600.0)


class PgRepoIndex:
    """``RepoIndex`` 的 PostgreSQL 实现。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def replace_file(
        self,
        project_root: str,
        path: str,
        symbols: Sequence[SymbolRow],
        edges: Sequence[EdgeRow],
    ) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM repo_symbols WHERE project_root = $1 AND path = $2",
                project_root,
                path,
            )
            await conn.execute(
                "DELETE FROM repo_edges WHERE project_root = $1 AND src_path = $2",
                project_root,
                path,
            )
            if symbols:
                await conn.executemany(
                    "INSERT INTO repo_symbols"
                    " (project_root, path, symbol, kind, line, end_line, signature)"
                    " VALUES ($1, $2, $3, $4, $5, $6, $7)"
                    " ON CONFLICT (project_root, path, symbol, line) DO UPDATE SET"
                    " kind = excluded.kind, end_line = excluded.end_line,"
                    " signature = excluded.signature",
                    [
                        (project_root, path, name, kind, line, end_line, signature)
                        for name, kind, line, end_line, signature in symbols
                    ],
                )
            if edges:
                await conn.executemany(
                    "INSERT INTO repo_edges (project_root, src_path, dst_path, kind, symbol)"
                    " VALUES ($1, $2, $3, $4, $5)"
                    " ON CONFLICT (project_root, src_path, dst_path, kind, symbol) DO NOTHING",
                    [(project_root, path, dst, kind, symbol) for dst, kind, symbol in edges],
                )

    async def reverse_dependents(
        self, project_root: str, path: str, *, max_hops: int = 3
    ) -> dict[str, int]:
        """返回 {依赖方路径: 跳数}，不含起点自身。"""
        seen: dict[str, int] = {}
        frontier = [path]
        for hop in range(1, max(1, max_hops) + 1):
            if not frontier:
                break
            rows = await self._pool.fetch(
                "SELECT DISTINCT src_path FROM repo_edges"
                " WHERE project_root = $1 AND dst_path = ANY($2::text[])"
                "   AND kind IN ('import', 'call')",
                project_root,
                frontier,
            )
            frontier = [
                str(row["src_path"])
                for row in rows
                if str(row["src_path"]) not in seen and str(row["src_path"]) != path
            ]
            for item in frontier:
                seen[item] = hop
        return seen

    async def reinforce_edges(self, project_root: str, pairs: Sequence[tuple[str, str]]) -> None:
        """I6 访问强化：对 (src→dst) 边做「按流逝时间衰减 + 单次强化」后写回。

        dt 按小时计（tau=300 ≈ 半衰期 8.7 天），权重上限由 physarum 纯函数约束。
        """
        if not pairs:
            return
        now = datetime.now(UTC)
        async with self._pool.acquire() as conn, conn.transaction():
            for src, dst in dict.fromkeys(pairs):
                row = await conn.fetchrow(
                    "SELECT weight, updated_at FROM repo_edges"
                    " WHERE project_root = $1 AND src_path = $2 AND dst_path = $3"
                    " ORDER BY updated_at DESC LIMIT 1",
                    project_root,
                    src,
                    dst,
                )
                base = float(row["weight"]) if row is not None else 1.0
                dt = _hours_since(str(row["updated_at"]), now) if row is not None else 0.0
                await conn.execute(
                    "UPDATE repo_edges SET weight = $1, updated_at = $2"
                    " WHERE project_root = $3 AND src_path = $4 AND dst_path = $5",
                    reinforce(base, flow=1.0, dt=dt),
                    _now_iso(),
                    project_root,
                    src,
                    dst,
                )

    async def edge_weights(self, project_root: str, dst_path: str) -> dict[str, float]:
        """dst 的各依赖边权重（{src: weight}），影响面同跳数内的次级排序用。"""
        rows = await self._pool.fetch(
            "SELECT src_path, MAX(weight) AS w FROM repo_edges"
            " WHERE project_root = $1 AND dst_path = $2 GROUP BY src_path",
            project_root,
            dst_path,
        )
        return {str(row["src_path"]): float(row["w"]) for row in rows}

    async def symbols_named(self, project_root: str, name: str) -> list[tuple[str, str, int]]:
        """按符号名查定义位置（(path, kind, line)）——取证与影响面展示用。"""
        rows = await self._pool.fetch(
            "SELECT path, kind, line FROM repo_symbols"
            " WHERE project_root = $1 AND symbol = $2 ORDER BY path, line",
            project_root,
            name,
        )
        return [(str(r["path"]), str(r["kind"]), int(r["line"])) for r in rows]

    async def clear(self, project_root: str) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("DELETE FROM repo_symbols WHERE project_root = $1", project_root)
            await conn.execute("DELETE FROM repo_edges WHERE project_root = $1", project_root)
