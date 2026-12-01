"""Trace 采集集成：直接调用 ForgeService 也能产生完整事件链。

存储（2026-11-30）：Trace 落 PostgreSQL（pg_pool），假件复用 test_agent_loop。
"""

from __future__ import annotations

from devprompt_ai.config import AppConfig
from devprompt_ai.domain.agent.action import AgentAction
from devprompt_ai.domain.obs.contract.trace import TraceKind
from devprompt_ai.harness.obs.trace_collector import TraceCollectorImpl
from devprompt_ai.harness.obs.traced_ports import (
    TracedDecider,
    TracedGenerator,
    TracedReader,
    TracedRunner,
)
from devprompt_ai.harness.process import SymbolTableProvider
from devprompt_ai.memory.pg.trace_store import PgTraceStore
from devprompt_ai.service import ForgeService
from test_agent_loop import (
    FakeGenerator,
    FakeReader,
    FakeRunner,
    FakeStore,
    ScriptedDecider,
    _action,
    _symbols,
)


async def test_direct_optimize_records_full_trace(pg_pool) -> None:  # type: ignore[no-untyped-def]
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
        reader=TracedReader(FakeReader({"src/ui/button.tsx", "src/ui/button.test.tsx"}), collector),
        generator=TracedGenerator(FakeGenerator(), collector),
        symbols_provider=SymbolTableProvider(FakeRunner(), ttl_seconds=0.0),
        symbols_override=_symbols(),
        trace=collector,
        pool=pg_pool,
    )
    snap = await svc.optimize("local", ".", "把提交按钮改成 primary-500", request_id="req-1")
    await collector.flush_all()

    traces = await store.list_traces(snap.session_id)
    assert len(traces) == 1
    events = await store.list_trace_events(traces[0].trace_id)
    kinds = {event.kind for event in events}
    assert TraceKind.TURN_START.value in kinds
    assert TraceKind.TURN_END.value in kinds
    assert TraceKind.ACTION_START.value in kinds
    assert TraceKind.ACTION_END.value in kinds
    assert TraceKind.DECISION.value in kinds
    assert TraceKind.DECISION_RESULT.value in kinds
    assert TraceKind.FILE.value in kinds
    assert TraceKind.TOOL.value in kinds
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    start = next(event for event in events if event.kind == TraceKind.TURN_START.value)
    assert start.input["sentence"] == "把提交按钮改成 primary-500"
    assert "session_data" in start.input
