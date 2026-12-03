"""MCP 服务端：工具注册与快照渲染，业务仍走 ForgeService。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from devprompt_ai.domain.memory.ports import MemoryHit
from devprompt_ai.interfaces.mcp.server import build_server, render_snapshot


def _snapshot(**overrides: Any) -> SimpleNamespace:
    base = {
        "status": "done",
        "state": "DONE",
        "session_id": "s1",
        "questions": [],
        "variant": SimpleNamespace(title="方案", body="正文"),
        "target": None,
        "message": "",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class _FakeMemory:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def arecall(self, bank: str, query: str, *, max_tokens: int = 1200) -> list[MemoryHit]:
        self.calls.append((bank, query))
        return [MemoryHit(memory_id="m1", text="项目用 pnpm", tags=("note",))]

    async def aget(self, bank: str, memory_id: str) -> MemoryHit | None:
        self.calls.append((bank, memory_id))
        return MemoryHit(memory_id=memory_id, text="项目用 pnpm") if memory_id == "m1" else None


def test_render_includes_variant_and_session() -> None:
    text = render_snapshot(_snapshot())
    assert "方案" in text and "正文" in text
    assert "s1" in text


def test_render_includes_questions() -> None:
    text = render_snapshot(_snapshot(questions=[SimpleNamespace(ask="要改哪个页面？")]))
    assert "要改哪个页面？" in text


def test_server_registers_tools_and_delegates_to_service() -> None:
    calls: list[tuple[str, str]] = []

    class FakeService:
        memory = None

        async def optimize(self, user_id: str, project: str, sentence: str, **kwargs: Any):
            calls.append((project, sentence))
            return _snapshot()

    async def _factory() -> Any:
        return FakeService()

    server = build_server(_factory)

    async def _go() -> tuple[list[str], Any]:
        tools = await server.list_tools()
        result = await server.call_tool(
            "optimize_prompt", {"requirement": "改按钮颜色", "project_root": "/proj"}
        )
        return [tool.name for tool in tools], result

    names, result = asyncio.run(_go())
    assert set(names) == {"optimize_prompt", "memory_search", "memory_get", "memory_forget"}
    assert calls == [("/proj", "改按钮颜色")]
    assert "方案" in str(result)


def test_memory_tools_return_ids_and_degrade_when_disabled() -> None:
    class DisabledService:
        memory = None

        async def optimize(self, *args: Any, **kwargs: Any) -> Any:
            return _snapshot()

    async def _factory() -> Any:
        return DisabledService()

    server = build_server(_factory)
    result = asyncio.run(server.call_tool("memory_search", {"query": "包管理器"}))
    assert "memory_disabled" in str(result)


def test_memory_tools_use_project_bank() -> None:
    memory = _FakeMemory()

    class FakeService:
        async def optimize(self, *args: Any, **kwargs: Any) -> Any:
            return _snapshot()

    service = FakeService()
    service.memory = memory  # type: ignore[attr-defined]

    async def _factory() -> Any:
        return service

    server = build_server(_factory)

    async def _go() -> tuple[Any, Any]:
        search = await server.call_tool(
            "memory_search", {"query": "包管理器", "project_root": "D:/repo"}
        )
        detail = await server.call_tool(
            "memory_get", {"memory_id": "m1", "project_root": "D:/repo"}
        )
        return search, detail

    search, detail = asyncio.run(_go())
    assert "m1" in str(search) and "项目用 pnpm" in str(search)
    assert "项目用 pnpm" in str(detail)
    assert memory.calls[0][1] == "包管理器"
    assert memory.calls[0][0].startswith("devprompt-proj-")
