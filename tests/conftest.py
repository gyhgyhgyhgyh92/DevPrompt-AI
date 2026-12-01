"""测试全局夹具：本地设置源默认禁用 + PostgreSQL 测试实例。

存储（2026-11-30）：SQLite 已退场，凡需要落库的用例一律用 ``pg_pool``。
一个测试会话只起一次 pg0；每个用例一个独立数据库，用例结束即 DROP，
互不污染，也无需在用例里手工清表。
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlsplit, urlunsplit

import pytest

#: 会话级 pg0 管理 DSN（指向实例自带的 postgres 库）。
_ADMIN_DSN: str | None = None
_ADMIN_PROCESS = None
_TMP_DIR: tempfile.TemporaryDirectory[str] | None = None


def _start_admin() -> str:
    global _ADMIN_DSN, _ADMIN_PROCESS, _TMP_DIR
    if _ADMIN_DSN is not None:
        return _ADMIN_DSN
    from pg0 import Pg0

    _TMP_DIR = tempfile.TemporaryDirectory(prefix="devprompt-pg-")
    pg = Pg0(
        # 实例名带 PID：并行跑多个 pytest 时互不抢占/停掉对方的实例。
        name=f"devprompt-test-{os.getpid()}",
        data_dir=_TMP_DIR.name,
        username="test",
        password="test",
        database="postgres",
    )
    info = pg.start()
    _ADMIN_PROCESS = pg
    _ADMIN_DSN = str(info.uri)
    return _ADMIN_DSN


def _swap_db(dsn: str, database: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit(parts._replace(path=f"/{database}"))


@pytest.fixture(scope="session")
def pg_admin_dsn() -> Iterator[str]:
    """整个测试会话共用的 pg0 实例；退出时停库并删临时目录。"""
    global _ADMIN_DSN, _ADMIN_PROCESS, _TMP_DIR
    dsn = _start_admin()
    yield dsn
    if _ADMIN_PROCESS is not None:
        _ADMIN_PROCESS.stop()
        _ADMIN_PROCESS = None
    _ADMIN_DSN = None
    if _TMP_DIR is not None:
        _TMP_DIR.cleanup()
        _TMP_DIR = None


@pytest.fixture
async def pg_dsn(pg_admin_dsn: str) -> AsyncIterator[str]:
    """每个用例一个全新数据库。"""
    import asyncpg

    name = f"t_{uuid.uuid4().hex[:12]}"
    conn = await asyncpg.connect(pg_admin_dsn)
    try:
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    yield _swap_db(pg_admin_dsn, name)
    conn = await asyncpg.connect(pg_admin_dsn)
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE datname = $1 AND pid <> pg_backend_pid()",
            name,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        await conn.close()


@pytest.fixture
async def pg_pool(pg_dsn: str):
    """已建好业务表的连接池（用例直接 new PgXxxStore(pool)）。"""
    import asyncpg

    from devprompt_ai.memory.pg.schema import init_schema

    pool = await asyncpg.create_pool(pg_dsn, min_size=1, max_size=4)
    try:
        await init_schema(pool)
        yield pool
    finally:
        await pool.close()


@pytest.fixture(autouse=True)
def _disable_memory_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试不拉起真实记忆引擎：build_default 的 Hindsight 启动含建库+迁移+模型加载，
    会把首次请求拖到 30s 以上；需要引擎行为的用例用 monkeypatch.setenv 显式打开。
    （经 os.environ 继承，对 live server 子进程同样生效。）"""
    monkeypatch.setenv("MEMORY_ENABLED", "0")


@pytest.fixture(autouse=True)
def _disable_local_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEVPROMPT_SETTINGS_FILE", "")
    monkeypatch.setenv("DEVPROMPT_SETTINGS_DB", "")


@pytest.fixture(autouse=True)
def _reset_telemetry() -> Iterator[None]:
    """遥测开关是进程级全局态（observability.logging），用例间必须复位。"""
    from devprompt_ai.observability.logging import set_telemetry

    set_telemetry(True)
    yield
    set_telemetry(True)


async def wait_until(predicate, timeout: float = 2.0) -> None:  # type: ignore[no-untyped-def]
    """轮询等待（运行管理器等后台任务用）。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("等待条件超时")
