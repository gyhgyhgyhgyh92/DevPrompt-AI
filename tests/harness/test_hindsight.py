"""Hindsight 记忆适配器测试（2026-11-30）：不依赖真实服务，用桩客户端验收参数契约。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from devprompt_ai.domain.memory.ports import (
    MemoryCandidate,
    MemoryPort,
    Origin,
    SessionKind,
)
from devprompt_ai.harness.hindsight import HindsightMemory


class _StubMemoryApi:
    def __init__(self) -> None:
        self.updated: list[tuple[str, str, str | None]] = []
        self.memory_items: dict[str, Any] = {}

    async def update_memory(self, bank: str, memory_id: str, request: Any) -> None:
        self.updated.append((bank, memory_id, request.state))

    async def get_memory(self, bank: str, memory_id: str) -> Any:
        return self.memory_items.get(memory_id)


class _StubClient:
    def __init__(self) -> None:
        self.banks: list[str] = []
        self.retains: list[dict[str, Any]] = []
        self.recalls: list[dict[str, Any]] = []
        self.lists: list[dict[str, Any]] = []
        self.memory = _StubMemoryApi()
        self.recall_results: list[Any] = []
        self.reflect_text = ""
        self.pages: list[Any] = []
        self.error: Exception | None = None
        self.calls = 0

    def _hit(self) -> None:
        self.calls += 1
        if self.error is not None:
            raise self.error

    async def acreate_bank(self, bank_id: str) -> None:
        self._hit()
        self.banks.append(bank_id)

    async def aretain(self, bank_id: str, content: str, **kwargs: Any) -> Any:
        self._hit()
        self.retains.append({"bank": bank_id, "content": content, **kwargs})
        return SimpleNamespace(success=True)

    async def arecall(self, bank_id: str, query: str, **kwargs: Any) -> Any:
        self._hit()
        self.recalls.append({"bank": bank_id, "query": query, **kwargs})
        return SimpleNamespace(results=self.recall_results)

    async def areflect(self, bank_id: str, query: str, **kwargs: Any) -> Any:
        self._hit()
        return SimpleNamespace(text=self.reflect_text)

    async def alist_memories(self, bank_id: str, **kwargs: Any) -> Any:
        self._hit()
        self.lists.append({"bank": bank_id, **kwargs})
        return SimpleNamespace(items=self.pages.pop(0) if self.pages else [])

    async def aclose(self) -> None:
        pass


def _candidate(**overrides: Any) -> MemoryCandidate:
    base: dict[str, Any] = {
        "text": "项目统一用 pnpm 管理依赖",
        "origin": Origin.OWNER,
        "session_kind": SessionKind.INTERACTIVE,
        "session_id": "s1",
        "turn_index": 3,
        "tags": ("curated",),
    }
    base.update(overrides)
    return MemoryCandidate(**base)


def _memory() -> tuple[HindsightMemory, _StubClient]:
    stub = _StubClient()
    return HindsightMemory(base_url="http://127.0.0.1:1", client=stub), stub  # type: ignore[arg-type]


def test_implements_port() -> None:
    memory, _ = _memory()
    assert isinstance(memory, MemoryPort)


async def test_recall_maps_hits_and_skips_empty_text() -> None:
    memory, stub = _memory()
    stub.recall_results = [
        SimpleNamespace(
            id="m1", text="  项目用 pnpm  ", tags=["curated"], scores=SimpleNamespace(final=0.62)
        ),
        SimpleNamespace(id="m2", text="   ", tags=None, scores=None),
    ]

    hits = await memory.arecall("proj", "包管理器", max_tokens=800)

    assert [(h.memory_id, h.text, h.score, h.tags) for h in hits] == [
        ("m1", "项目用 pnpm", 0.62, ("curated",))
    ]
    assert stub.recalls == [{"bank": "proj", "query": "包管理器", "max_tokens": 800}]


async def test_retain_carries_provenance_and_stable_operation_id() -> None:
    memory, stub = _memory()
    candidate = _candidate()

    assert await memory.aretain("proj", candidate, tags=("daily:2026-11-30",)) is True
    await memory.aretain("proj", candidate)

    first, second = stub.retains
    assert stub.banks == ["proj"]
    assert first["document_id"] == "session:s1"
    assert first["metadata"] == {
        "origin": "owner",
        "session_kind": "interactive",
        "session_id": "s1",
        "turn_index": "3",
    }
    assert first["tags"] == ["curated", "daily:2026-11-30"]
    assert first["update_mode"] == "append"
    assert first["retain_async"] is True
    assert first["operation_id"] == second["operation_id"]


async def test_retain_without_session_omits_append_mode() -> None:
    """无 session 的候选没有 document_id：带 append 会被服务端 400 拒绝。"""
    memory, stub = _memory()

    await memory.aretain("proj", _candidate(session_id=""))

    assert stub.retains[0]["document_id"] is None
    assert stub.retains[0]["update_mode"] is None


async def test_failure_degrades_and_short_circuits() -> None:
    memory, stub = _memory()
    stub.error = RuntimeError("down")

    assert await memory.arecall("proj", "查询") == []
    assert await memory.aretain("proj", _candidate()) is False
    assert await memory.areflect("proj", "归纳") == ""
    assert await memory.aforget("proj", session_id="s1") == 0

    assert stub.calls == 1  # 首次失败后 60 秒内不再触网
    assert stub.retains == []


async def test_forget_invalidates_only_valid_memories() -> None:
    memory, stub = _memory()
    stub.pages = [
        [
            SimpleNamespace(id="a", state="valid"),
            SimpleNamespace(id="b", state="invalidated"),
        ]
    ]

    assert await memory.aforget("proj", session_id="s1") == 1
    assert stub.lists == [{"bank": "proj", "document_id": "session:s1", "limit": 100, "offset": 0}]
    assert stub.memory.updated == [("proj", "a", "invalidated")]
    assert await memory.aforget("proj") == 0


async def test_get_maps_memory_and_tolerates_missing() -> None:
    memory, stub = _memory()
    stub.memory.memory_items = {
        "m1": SimpleNamespace(id="m1", text="正文", tags=["curated"]),
        "m2": SimpleNamespace(id="m2", text="  ", tags=None),
    }

    hit = await memory.aget("proj", "m1")
    assert hit is not None and (hit.memory_id, hit.text, hit.tags) == ("m1", "正文", ("curated",))
    assert await memory.aget("proj", "m2") is None  # 空正文按不存在处理
    assert await memory.aget("proj", "") is None


async def test_list_skips_invalidated_and_maps_fields() -> None:
    memory, stub = _memory()
    stub.pages = [
        [
            SimpleNamespace(
                id="a", text=" 项目用 pnpm ", tags=["note"], state="valid", fact_type="world"
            ),
            SimpleNamespace(
                id="b", text="旧约定", tags=None, state="invalidated", fact_type="world"
            ),
            SimpleNamespace(
                id="c",
                text="派生观察",
                tags=None,
                state="valid",
                fact_type="observation",
                source_memory_ids=["a"],
            ),
            SimpleNamespace(id="d", text="  ", tags=None, state="valid", fact_type="world"),
        ]
    ]

    hits = await memory.alist("proj", limit=10, offset=5)

    assert [(h.memory_id, h.text, h.tags) for h in hits] == [("a", "项目用 pnpm", ("note",))]
    assert stub.lists == [{"bank": "proj", "limit": 10, "offset": 5}]


async def test_invalidate_marks_state_and_rejects_empty_id() -> None:
    memory, stub = _memory()

    assert await memory.ainvalidate("proj", "a") is True
    assert stub.memory.updated == [("proj", "a", "invalidated")]
    assert await memory.ainvalidate("proj", "  ") is False
    assert stub.memory.updated == [("proj", "a", "invalidated")]
