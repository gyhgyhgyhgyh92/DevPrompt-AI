"""内嵌 PostgreSQL 实例的生命周期（2026-11-30 重构）。

职责边界：**只负责把库拉起来并给出 DSN**，不建表、不建池——那分别属于
``schema.init_schema`` 与 ``pool.create_pool``。

外部库模式：设置环境变量 ``DEVPROMPT_DATABASE_URL`` 后完全跳过 pg0，
用于「pg0 二进制不可用」或「用户已有自建 PostgreSQL」的场景。这是 pg0 的
官方替代路径，不是降级——语义与内嵌模式完全一致。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import asyncpg

#: 业务库名（Hindsight 用另一个库名 ``hindsight``，同实例不同库）。
DEFAULT_DATABASE = "devprompt"

#: Hindsight 自有的库。它跑自己的 alembic 迁移，我们不建表、不改结构。
HINDSIGHT_DATABASE = "hindsight"

_ENV_DSN = "DEVPROMPT_DATABASE_URL"

# shortcut: 固定口令 + 仅监听 127.0.0.1。单机单用户工具可接受；
# 若将来允许多用户共用同一实例，必须改为按安装随机生成并持久化。
_DEFAULT_USER = "devprompt"
_DEFAULT_PASSWORD = "devprompt"


@dataclass(frozen=True, slots=True)
class Pg0Config:
    """内嵌实例参数。``data_dir`` 必须在应用数据目录内，便于整体备份与卸载。"""

    data_dir: str
    name: str = "devprompt"
    username: str = _DEFAULT_USER
    password: str = _DEFAULT_PASSWORD
    database: str = DEFAULT_DATABASE


class Pg0Process:
    """持有 pg0 实例句柄；``start()`` 幂等，``stop()`` 可重复调用。"""

    def __init__(self, cfg: Pg0Config) -> None:
        self._cfg = cfg
        self._pg: Any = None

    def external_dsn(self) -> str | None:
        """环境变量指定的外部库 DSN；未设置返回 None。"""
        value = os.environ.get(_ENV_DSN, "").strip()
        return value or None

    def start(self) -> str:
        """返回业务库 DSN。已设置外部 DSN 时直接返回它，不启动 pg0。"""
        external = self.external_dsn()
        if external:
            return external

        if self._pg is None:
            from pg0 import Pg0, Pg0Error

            self._pg = Pg0(
                name=self._cfg.name,
                data_dir=self._cfg.data_dir,
                username=self._cfg.username,
                password=self._cfg.password,
                database=self._cfg.database,
            )
            try:
                info = self._pg.start()
            except Pg0Error as exc:
                # Windows 下 pg0.exe 把 "already running" 写到 stdout，包装层读不到
                # stderr 只抛出通用 Pg0Error，所以统一用 info() 判定：实例在跑就复用。
                # 场景：Ctrl+C 被强杀时 atexit 不执行，同名实例留在后台。
                try:
                    uri = self._pg.uri
                except Exception:  # noqa: BLE001 - info 解析失败时保留原始错误
                    uri = None
                if not uri:
                    raise exc
                return str(uri)
            return str(info.uri)
        return str(self._pg.uri)

    def stop(self) -> None:
        if self._pg is not None:
            try:
                self._pg.stop()
            finally:
                self._pg = None


def _swap_database(dsn: str, database: str) -> str:
    """把 DSN 的库名替换掉，保留账号/主机/端口/查询串。"""
    parts = urlsplit(dsn)
    if not parts.path or parts.path == "/":
        raise ValueError(f"DSN 缺少库名: {dsn!r}")
    return urlunsplit(parts._replace(path=f"/{database}"))


async def ensure_database(dsn: str, database: str) -> str:
    """确保目标库存在，返回指向它的 DSN（幂等）。

    ``CREATE DATABASE`` 不能出现在事务块里，也不能加 ``IF NOT EXISTS``，
    因此先查 ``pg_database`` 再决定是否创建。
    """
    conn = await asyncpg.connect(dsn)
    try:
        exists = await conn.fetchval("select 1 from pg_database where datname=$1", database)
        if not exists:
            # 库名来自常量，不接受外部输入，故直接内插（标识符无法参数化）。
            await conn.execute(f'create database "{database}"')
    finally:
        await conn.close()
    return _swap_database(dsn, database)
