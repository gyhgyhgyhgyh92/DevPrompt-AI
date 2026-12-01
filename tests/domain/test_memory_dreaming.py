"""Dreaming 三阶段测试：分桶、门禁晋升与失败回落（不依赖真实服务）。"""

from __future__ import annotations

from typing import Any

from devprompt_ai.domain.memory.banks import GLOBAL_BANK, project_bank
from devprompt_ai.domain.memory.dreaming import DreamingEngine, bucket_candidates
from devprompt_ai.domain.memory.ports import MemoryHit, Origin, SessionKind


class _FakeMemory:
    def __init__(self, *, reflect_text: str = "", fail_reflect: bool = False) -> None:
        self.retained: list[tuple[str, Any, tuple[str, ...]]] = []
        self.reflect_text = reflect_text
        self.fail_reflect = fail_reflect

    async def arecall(self, bank: str, query: str, *, max_tokens: int = 1200) -> list[MemoryHit]:
        return []

    async def aretain(
        self, bank: str, candidate: Any, *, tags: tuple[str, ...] = ()
    ) -> bool:
        self.retained.append((bank, candidate, tags))
        return True

    async def areflect(self, bank: str, query: str) -> str:
        if self.fail_reflect:
            raise RuntimeError("down")
        return self.reflect_text

    async def aget(self, bank: str, memory_id: str) -> MemoryHit | None:
        return None

    async def aforget(self, bank: str, *, session_id: str = "") -> int:
        return 0


def test_bucket_candidates_dedupes_and_counts() -> None:
    candidates = bucket_candidates(
        ["用 pnpm", " 用  pnpm  ", "用 pip", "", "  "],
        origin=Origin.AGENT,
        session_kind=SessionKind.INTERACTIVE,
        session_ids=("s1",),
    )
    assert [c.text for c in candidates] == ["用 pnpm", "用 pip"]
    assert candidates[0].recall_count == 2
    assert candidates[0].score == 2 / 3
    assert candidates[0].unique_queries == 1


def test_project_bank_is_stable_and_global_for_empty() -> None:
    assert project_bank("") == GLOBAL_BANK
    assert project_bank("D:/repo") == project_bank("D:/repo")
    assert project_bank("D:/repo").startswith("devprompt-proj-")


async def test_engine_promotes_passing_buckets_and_reflection() -> None:
    memory = _FakeMemory(reflect_text="用户坚持用 pnpm 管理依赖")
    engine = DreamingEngine(memory)

    report = await engine.run(
        "proj",
        ["用 pnpm", "用 pnpm", "用 pnpm", "用 pnpm"],
        session_ids=("s1", "s2"),
    )

    assert report.buckets == 1
    assert report.promoted == 1
    assert report.reflected is True
    assert len(memory.retained) == 2  # 原文桶 + 归纳
    assert memory.retained[0][2] == ("curated",)


async def test_engine_falls_back_when_reflect_fails() -> None:
    memory = _FakeMemory(fail_reflect=True)
    engine = DreamingEngine(memory)

    report = await engine.run(
        "proj",
        ["用 pnpm", "用 pnpm", "用 pnpm", "用 pnpm"],
        session_ids=("s1", "s2"),
    )

    assert report.reflected is False
    assert report.promoted == 1  # 归纳失败不拦 append-only 晋升
    assert len(memory.retained) == 1


async def test_engine_skips_single_occurrence() -> None:
    memory = _FakeMemory()
    engine = DreamingEngine(memory)

    report = await engine.run("proj", ["只出现过一次"], session_ids=("s1",))

    assert report.promoted == 0
    assert report.skipped == {"low_score": 1}
    assert memory.retained == []


async def test_engine_empty_input_is_noop() -> None:
    memory = _FakeMemory()
    report = await DreamingEngine(memory).run("proj", [])
    assert report.buckets == 0 and report.promoted == 0
    assert memory.retained == []
