"""PostgreSQL 连接池（2026-11-30 重构）：全异步单池，替代 SQLite 的「每操作建连 + to_thread」。

池的生命周期与 pg0 绑定：进程启动后 ``create_pool``，退出前 ``close``。
"""

from __future__ import annotations

import asyncpg

#: 本地单用户工具：并发上限远低于默认 10 也够用，留 10 是为了给观测/评测脚本并存留余量。
POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 10


async def create_pool(dsn: str) -> asyncpg.Pool:
    """按固定水位建池。

    保留 asyncpg 的默认语句缓存：本机直连（不经 PgBouncer），缓存能省掉重复解析开销；
    ``statement_cache_size=0`` 只适用于事务级连接池，用在这里是纯损失。
    """
    return await asyncpg.create_pool(dsn, min_size=POOL_MIN_SIZE, max_size=POOL_MAX_SIZE)


async def server_version(pool: asyncpg.Pool) -> str:
    """返回服务端版本串；连接不可用时由 asyncpg 抛出，调用方决定降级。"""
    return str(await pool.fetchval("select version()"))
