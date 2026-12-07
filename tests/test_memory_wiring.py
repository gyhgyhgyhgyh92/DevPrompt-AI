"""记忆接线测试（2026-12-03）：偏好分桶落库 + 管理入口路由。

只覆盖 service 层的分支决策：哪些内容写进哪个桶、变化才写、删哪条走哪个方法。
Hindsight 适配器自身的参数契约在 tests/harness/test_hindsight.py。
"""

from __future__ import annotations

from typing import Any

from devprompt_ai.config import AppConfig
from devprompt_ai.domain.memory.banks import project_bank
from devprompt_ai.domain.memory.ports import MemoryHit
from devprompt_ai.domain.models import FlowSession, ProjectNote, SessionSummary
from devprompt_ai.harness.process import SymbolTableProvider
from devprompt_ai.service import ForgeService, advance_dream_counter
from test_service import (
    FakeDecider,
    FakeGenerator,
    FakePool,
    FakeReader,
    FakeRunner,
    FakeStore,
    _symbols,
)


class FakeNotes:
    """只记录 upsert；其余协议方法返回空值（service 不依赖它们）。"""

    def __init__(self) -> None:
        self.upserted: list[ProjectNote] = []

    async def upsert(self, note: ProjectNote) -> None:
        self.upserted.append(note)

    async def record_from_session(self, project_root: str, data: dict[str, Any]) -> None:
        return None

    async def search(
        self, project_root: str, *, target_key: str = "", limit: int = 5
    ) -> list[ProjectNote]:
        return []

    async def recall_style(self, *, limit: int = 2, max_tokens: int = 200) -> list[ProjectNote]:
        return []

    async def archive_stale(
        self, project_root: str, *, max_age_days: int = 180, max_rows: int = 500
    ) -> int:
        return 0


class FakeMemory:
    """记录调用参数；返回值固定，便于断言路由到哪个桶。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []

    async def alist(self, bank: str, *, limit: int = 50, offset: int = 0) -> list[MemoryHit]:
        self.calls.append(("list", bank, limit))
        return [MemoryHit(memory_id="m1", text="项目用 pnpm", tags=("note",), score=0.5)]

    async def ainvalidate(self, bank: str, memory_id: str) -> bool:
        self.calls.append(("invalidate", bank, memory_id))
        return True

    async def aforget(self, bank: str, *, session_id: str = "") -> int:
        self.calls.append(("forget", bank, session_id))
        return 2


def _service(*, notes: Any = None, memory: Any = None) -> ForgeService:
    return ForgeService(
        cfg=AppConfig(_env_file=None),  # type: ignore[call-arg]
        decider=FakeDecider([0.9] * 7),
        sessions=FakeStore(),
        runner=FakeRunner(),
        reader=FakeReader({"src/ui/button.tsx"}),
        generator=FakeGenerator(),
        symbols_provider=SymbolTableProvider(FakeRunner(), ttl_seconds=0.0),
        symbols_override=_symbols(),
        pool=FakePool(),
        notes=notes,
        memory=memory,
    )


def _session(root: str = "D:/repo") -> FlowSession:
    return FlowSession(
        session_id="s1",
        user_id="local",
        state="ASKING",
        data={
            "project_root": root,
            # 同一维度连续两次点同一选项：达到「最近 5 次里 ≥2 次」的阈值
            "clarification_signals": [
                {
                    "key": "scope",
                    "header": "改动范围",
                    "kind": "option",
                    "labels": ["只改前端"],
                },
                {
                    "key": "scope",
                    "header": "改动范围",
                    "kind": "option",
                    "labels": ["只改前端"],
                },
            ],
        },
    )


async def test_preferences_split_into_project_and_global_banks() -> None:
    notes = FakeNotes()
    svc = _service(notes=notes)

    await svc._persist_preferences(_session())

    stored = {(note.project_root, note.kind, note.key) for note in notes.upserted}
    assert ("D:/repo", "preference", "clarify") in stored, "项目桶存细节（含选项名）"
    assert ("", "preference", "style") in stored, "全局桶只存回答风格"
    assert all(len(note.value) <= 400 for note in notes.upserted), "超长会被记忆门禁拒绝"


async def test_preferences_are_not_rewritten_when_unchanged() -> None:
    notes = FakeNotes()
    svc = _service(notes=notes)
    session = _session()

    await svc._persist_preferences(session)
    await svc._persist_preferences(session)

    assert len(notes.upserted) == 2, "汇总未变化时不重复写"


async def test_preferences_without_project_only_write_global() -> None:
    notes = FakeNotes()
    svc = _service(notes=notes)

    await svc._persist_preferences(_session(root=""))

    assert {(note.project_root, note.key) for note in notes.upserted} == {("", "style")}


async def test_memory_admin_routes_to_project_bank() -> None:
    memory = FakeMemory()
    svc = _service(memory=memory)

    items = await svc.list_memories("D:/repo")
    assert items == [{"memory_id": "m1", "text": "项目用 pnpm", "tags": ["note"], "score": 0.5}]
    assert await svc.forget_memory("D:/repo", "m1") is True
    assert await svc.forget_session_memory("D:/repo", "s1") == 2

    bank = project_bank("D:/repo")
    assert memory.calls == [
        ("list", bank, 50),
        ("invalidate", bank, "m1"),
        ("forget", bank, "s1"),
    ]


async def test_memory_admin_is_noop_when_disabled() -> None:
    svc = _service()

    assert await svc.list_memories("D:/repo") == []
    assert await svc.forget_memory("D:/repo", "m1") is False
    assert await svc.forget_session_memory("D:/repo", "s1") == 0


def _summary(session_id: str, project_root: str) -> SessionSummary:
    return SessionSummary(
        session_id=session_id,
        state="DONE",
        project="repo",
        updated_at="2026-12-05T00:00:00",
        project_root=project_root,
    )


def test_dream_counter_fires_on_interval_per_project() -> None:
    counters: dict[str, tuple[str, int]] = {}
    fired = [advance_dream_counter(counters, "D:/repo", f"t{i}", 3) for i in range(1, 7)]
    assert fired == [False, False, True, False, False, True]


def test_dream_counter_ignores_repeat_finish_of_same_turn() -> None:
    # 同一 turn 会因 ASK 与 DONE 各收尾一次，只应计一次
    counters: dict[str, tuple[str, int]] = {}
    assert advance_dream_counter(counters, "D:/repo", "t1", 2) is False
    assert advance_dream_counter(counters, "D:/repo", "t1", 2) is False
    assert advance_dream_counter(counters, "D:/repo", "t2", 2) is True


def test_dream_counter_keeps_projects_independent() -> None:
    counters: dict[str, tuple[str, int]] = {}
    advance_dream_counter(counters, "D:/a", "t1", 2)
    assert advance_dream_counter(counters, "D:/b", "t1", 2) is False
    assert advance_dream_counter(counters, "D:/a", "t2", 2) is True


def test_dream_counter_disabled_when_interval_zero() -> None:
    counters: dict[str, tuple[str, int]] = {}
    assert all(advance_dream_counter(counters, "D:/repo", f"t{i}", 0) is False for i in range(5))
    assert counters == {}
