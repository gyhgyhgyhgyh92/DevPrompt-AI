"""P3 清理回归：token 口径统一、记忆归档、符号表/排序缓存有界 LRU。"""

from __future__ import annotations

import asyncio
from typing import Any

from devprompt_ai.domain.context.build_context import estimate_tokens as build_estimate
from devprompt_ai.domain.context.tokens import estimate_tokens as unified_estimate
from devprompt_ai.domain.memory.banks import project_bank
from devprompt_ai.domain.memory.ports import MemoryCandidate, MemoryHit
from devprompt_ai.domain.models import ProjectNote
from devprompt_ai.harness.memory_notes import MemoryProjectNotes


def test_token_estimate_unified() -> None:
    text = "把提交按钮改成 primary 颜色，中文 English mix"
    assert build_estimate(text) == unified_estimate(text)


class _FakeMemory:
    """记忆端口替身：只记录写入并按预置命中返回。"""

    def __init__(self) -> None:
        self.retained: list[tuple[str, MemoryCandidate, tuple[str, ...]]] = []
        self.hits: list[MemoryHit] = []

    async def arecall(
        self, bank: str, query: str, *, max_tokens: int = 1200
    ) -> list[MemoryHit]:
        return self.hits

    async def aretain(
        self, bank: str, candidate: MemoryCandidate, *, tags: tuple[str, ...] = ()
    ) -> bool:
        self.retained.append((bank, candidate, tags))
        return True


async def test_memory_project_notes_roundtrip_and_archive_is_engine_owned() -> None:
    """L2 已迁到 Hindsight：写入带 note 标签，召回按标签过滤，归档交给记忆引擎。"""
    memory = _FakeMemory()
    store = MemoryProjectNotes(memory)
    note = ProjectNote(
        project_root="p",
        kind="target",
        key="old@x",
        value="v",
        evidence="",
        confidence=0.9,
        hit_count=0,
        last_hit_at="",
        superseded_by="",
        source="test",
    )
    await store.upsert(note)

    bank, candidate, tags = memory.retained[0]
    assert bank == project_bank("p")
    assert candidate.text == "v"
    assert tags == ("note",)
    assert {"note", "kind:target", "key:old@x"} <= set(candidate.tags)

    memory.hits = [
        MemoryHit(
            memory_id="m1",
            text="v",
            score=0.9,
            tags=("note", "kind:target", "key:old@x"),
        ),
        MemoryHit(memory_id="m2", text="噪声", score=0.5, tags=()),
    ]
    hits = await store.search("p", target_key="old@x")
    assert [item.key for item in hits] == ["old@x"]
    assert hits[0].value == "v"
    # 归档/失效由记忆引擎负责，适配器恒返回 0（协议保留）
    assert await store.archive_stale("p", max_age_days=0) == 0


def test_rank_cache_is_bounded() -> None:
    """排序缓存必须有容量上限：长进程内不能无限增长。"""
    from collections import OrderedDict

    from devprompt_ai import service as svc_module

    assert isinstance(svc_module._RANK_CACHE, OrderedDict)
    assert svc_module._RANK_CACHE_CAPACITY > 0


def test_symbol_table_multi_slot_lru() -> None:
    from devprompt_ai.harness.process import SymbolTableProvider

    class FakeRunner:
        calls = 0

        async def run(self, args: list[str], **_: Any) -> str:
            self.calls += 1
            return ""

    runner = FakeRunner()
    provider = SymbolTableProvider(runner, ttl_seconds=3600, capacity=2)  # type: ignore[arg-type]

    async def _run() -> None:
        provider.mtime_digest_override = "a"
        await provider.get("/proj/a")
        provider.mtime_digest_override = "b"
        await provider.get("/proj/b")
        calls_before = runner.calls
        provider.mtime_digest_override = "a"
        result = await provider.get("/proj/a")
        assert result.cache_hit is True
        assert runner.calls == calls_before  # 未重建
        # 刚访问过的 a 被移到最新，第三项目进入后驱逐的是 b（容量 2）
        provider.mtime_digest_override = "c"
        await provider.get("/proj/c")
        provider.mtime_digest_override = "b"
        evicted = await provider.get("/proj/b")
        assert evicted.cache_hit is False

    asyncio.run(_run())
