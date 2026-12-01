"""可观测性四模块 E2E 夹具：临时库、真实采集器、fake 端口与 ASGI 客户端。"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import FakeStack, build_stack

from devprompt_ai.config import AppConfig
from devprompt_ai.harness.obs.trace_collector import TraceCollectorImpl
from devprompt_ai.interfaces.api.app import create_app
from devprompt_ai.memory.pg.event_store import PgEventStore
from devprompt_ai.memory.pg.trace_store import PgTraceStore
from devprompt_ai.obs.registry import ObsModules, build_obs_modules
from devprompt_ai.runtime.events import EventBus


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """整个目录统一打 e2e 标记（conftest 的 pytestmark 不会继承到测试模块）。"""
    del config
    for item in items:
        if "e2e" in item.path.parts and "obs" in item.path.parts:
            item.add_marker(pytest.mark.e2e)


@pytest.fixture
def cfg() -> AppConfig:
    """隔离配置：三模块全开、告警冷却归零便于断言（库由 pg_pool 提供）。"""
    return AppConfig(  # type: ignore[call-arg]
        _env_file=None,
        obs_metrics_alert_cooldown_s=0,
    )


@pytest.fixture
async def modules(cfg: AppConfig, pg_pool: Any) -> ObsModules:
    built = build_obs_modules(cfg, pg_pool)
    await built.startup()
    return built


@pytest.fixture
def trace_store(pg_pool: Any) -> PgTraceStore:
    return PgTraceStore(pg_pool)


@pytest.fixture
async def collector(modules: ObsModules) -> TraceCollectorImpl:
    return modules.collector


@pytest.fixture
async def stack(
    cfg: AppConfig,
    collector: TraceCollectorImpl,
    trace_store: PgTraceStore,
    pg_pool: Any,
) -> FakeStack:
    return build_stack(cfg, collector, trace_store, pg_pool)


@pytest.fixture
async def event_bus(pg_pool: Any) -> EventBus:
    store = PgEventStore(pg_pool)
    await store.init_schema()
    return EventBus(store)


@pytest.fixture
def replay_pool(monkeypatch: pytest.MonkeyPatch, pg_pool: Any) -> None:
    """回放执行器组装 ForgeService 时未传 pool，这里补上测试池。

    shortcut: 仅补连接池，不改回放语义；src 的 ``ReplayExecutionAdapter`` 支持注入
    池之后删除本夹具（否则技能存储拿到 ``None`` 池，回放必然 AttributeError）。
    """
    from devprompt_ai.service import ForgeService

    original = ForgeService.__init__

    def _init(self: Any, **kwargs: Any) -> None:
        kwargs.setdefault("pool", pg_pool)
        original(self, **kwargs)

    monkeypatch.setattr(ForgeService, "__init__", _init)


@pytest.fixture
async def api_client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
