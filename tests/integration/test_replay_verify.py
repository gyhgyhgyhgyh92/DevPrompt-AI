"""Replay verify 端到端：用采到的 Trace 确定性重跑并自比对（不调真实 LLM/工具）。

存储（2026-11-30）：Trace/Replay 落 PostgreSQL（pg_pool）。
"""

from __future__ import annotations

import asyncio
from typing import Any

from devprompt_ai.config import AppConfig
from devprompt_ai.domain.agent.action import AgentAction
from devprompt_ai.harness.obs.trace_collector import TraceCollectorImpl
from devprompt_ai.harness.obs.traced_ports import (
    TracedDecider,
    TracedGenerator,
    TracedReader,
    TracedRunner,
    TracedSymbolProvider,
)
from devprompt_ai.harness.process import SymbolTableProvider
from devprompt_ai.memory.pg.replay_store import PgReplayStore
from devprompt_ai.memory.pg.trace_store import PgTraceStore
from devprompt_ai.obs.replay_service import ReplayService
from devprompt_ai.service import ForgeService
from test_agent_loop import (
    CtagsRunner,
    FakeGenerator,
    FakeReader,
    FakeRunner,
    FakeStore,
    ScriptedDecider,
    _action,
)

_EXISTING_FILES = {"src/ui/button.tsx", "src/ui/button.test.tsx"}


class _NoSkills:
    """回放执行体自建 service 时没有 pool；技能与回放无关，用空替身绕开 PG 读取。"""

    async def list_all(self) -> list[Any]:
        return []


async def test_replay_verify_matches_recorded_trace(pg_pool, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(ForgeService, "_skill_store", lambda _self: _NoSkills())
    store = PgTraceStore(pg_pool)
    collector = TraceCollectorImpl(store, buffer_size=100)
    decider = ScriptedDecider(
        actions=[
            _action(AgentAction.RETRIEVE),
            _action(AgentAction.PROBE),
            _action(AgentAction.GENERATE),
            _action(AgentAction.DELIVER),
        ]
    )
    svc = ForgeService(
        cfg=AppConfig(_env_file=None),  # type: ignore[call-arg]
        decider=TracedDecider(decider, collector),
        sessions=FakeStore(),
        runner=TracedRunner(FakeRunner(), collector),
        reader=TracedReader(FakeReader(_EXISTING_FILES), collector),
        generator=TracedGenerator(FakeGenerator(), collector),
        symbols_provider=TracedSymbolProvider(
            SymbolTableProvider(CtagsRunner(), ttl_seconds=0.0), collector
        ),
        trace=collector,
        pool=pg_pool,
    )
    snap = await svc.optimize("local", ".", "把提交按钮改成 primary-500", request_id="req-1")
    await collector.flush_all()

    traces = await store.list_traces(snap.session_id)
    assert len(traces) == 1, "一轮应产出一条 Trace"

    service = ReplayService(
        store,
        PgReplayStore(pg_pool),
        AppConfig(_env_file=None),  # type: ignore[call-arg]
    )
    await service.startup()
    record = await service.create(mode="verify", left_trace_id=traces[0].trace_id)

    latest = record
    nodes: list[Any] = []
    for _ in range(200):
        row, nodes = await service.get(record.run_id)
        if row is not None:
            latest = row
            if latest.status != "running":
                break
        await asyncio.sleep(0.02)

    bad = [node.diff for node in nodes if not node.match][:3]
    assert latest.status == "matched", bad or latest.error
    assert nodes, "回放应产出逐节点比对结果"
