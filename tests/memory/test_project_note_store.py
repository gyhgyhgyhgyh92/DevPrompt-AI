"""L2 项目记忆（MemoryProjectNotes，2026-11-30）：标签落库、召回过滤、自动写入分级。

旧的 SQLite 关键词打分（score_note / superseded / 命中回写）随存储退场：排序与失效
改由记忆引擎负责，这里锁定适配器契约——写什么标签、召回结果如何还原成 ProjectNote。
"""

from __future__ import annotations

from typing import Any

from devprompt_ai.domain.memory.banks import project_bank
from devprompt_ai.domain.memory.notes import normalize_key
from devprompt_ai.domain.memory.ports import MemoryCandidate, MemoryHit
from devprompt_ai.domain.models import ProjectNote
from devprompt_ai.harness.memory_notes import MemoryProjectNotes

_ROOT = "D:/repo"


class FakeMemoryPort:
    """内存版 MemoryPort：保留候选文本与标签，召回按写入顺序原样返回。"""

    def __init__(self) -> None:
        self.entries: dict[str, list[MemoryHit]] = {}
        self.retained: list[MemoryCandidate] = []
        self.retain_tags: list[tuple[str, ...]] = []
        self.queries: list[str] = []

    async def arecall(self, bank: str, query: str, *, max_tokens: int = 1200) -> list[MemoryHit]:
        self.queries.append(query)
        return list(self.entries.get(bank, []))

    async def aretain(
        self, bank: str, candidate: MemoryCandidate, *, tags: tuple[str, ...] = ()
    ) -> bool:
        self.retained.append(candidate)
        self.retain_tags.append(tags)
        self.entries.setdefault(bank, []).append(
            MemoryHit(
                memory_id=str(len(self.retained)),
                text=candidate.text,
                score=candidate.score,
                tags=candidate.tags + tags,
            )
        )
        return True

    async def areflect(self, bank: str, query: str) -> str:
        return ""

    async def aget(self, bank: str, memory_id: str) -> MemoryHit | None:
        return None

    async def aforget(self, bank: str, *, session_id: str = "") -> int:
        return 0


def _notes(memory: FakeMemoryPort) -> MemoryProjectNotes:
    return MemoryProjectNotes(memory)


def _note(key: str, *, kind: str = "decision", confidence: float = 0.8, **kw: Any) -> ProjectNote:
    return ProjectNote(
        project_root=_ROOT,
        kind=kind,
        key=key,
        value=str(kw.get("value", f"value for {key}")),
        confidence=confidence,
        superseded_by=str(kw.get("superseded_by", "")),
        source=str(kw.get("source", "auto")),
    )


class TestNormalizeKey:
    def test_keeps_symbol_and_tail_two_segments(self) -> None:
        assert normalize_key("SubmitButton", "src/ui/Button.tsx") == "submitbutton@ui/button.tsx"

    def test_windows_separators_and_case(self) -> None:
        assert normalize_key("SubmitButton", r"src\ui\Button.tsx") == "submitbutton@ui/button.tsx"


class TestUpsert:
    async def test_retains_tagged_candidate_in_project_bank(self) -> None:
        memory = FakeMemoryPort()
        await _notes(memory).upsert(_note("submitbutton@ui/button.tsx", value="只改配色"))

        assert memory.retain_tags == [("note",)]
        candidate = memory.retained[0]
        assert candidate.text == "只改配色"
        assert candidate.tags == (
            "note",
            "kind:decision",
            "key:submitbutton@ui/button.tsx",
            "confidence:0.80",
        )
        assert project_bank(_ROOT) in memory.entries


class TestSearch:
    async def test_maps_hits_back_to_project_notes(self) -> None:
        memory = FakeMemoryPort()
        notes = _notes(memory)
        await notes.upsert(_note("k@a/b.tsx", kind="target", value="Button 位于 a/b.tsx:3"))

        found = await notes.search(_ROOT, target_key="k@a/b.tsx")

        assert [note.key for note in found] == ["k@a/b.tsx"]
        assert found[0].kind == "target"
        assert found[0].value == "Button 位于 a/b.tsx:3"
        assert found[0].source == "memory"
        assert memory.queries == ["k@a/b.tsx"]

    async def test_hit_score_becomes_confidence(self) -> None:
        memory = FakeMemoryPort()
        memory.entries[project_bank(_ROOT)] = [
            MemoryHit(
                memory_id="1",
                text="只改配色",
                score=0.7,
                tags=("note", "kind:decision", "key:k@a/b.tsx"),
            )
        ]

        found = await _notes(memory).search(_ROOT, target_key="k@a/b.tsx")

        assert found[0].confidence == 0.7

    async def test_skips_non_note_memories(self) -> None:
        memory = FakeMemoryPort()
        memory.entries[project_bank(_ROOT)] = [
            MemoryHit(memory_id="1", text="闲聊", tags=("chat",)),
            MemoryHit(memory_id="2", text="约定", tags=("note", "kind:decision")),
        ]

        found = await _notes(memory).search(_ROOT, target_key="k@a/b.tsx")

        assert [note.value for note in found] == ["约定"]

    async def test_honors_limit(self) -> None:
        memory = FakeMemoryPort()
        notes = _notes(memory)
        for index in range(7):
            await notes.upsert(_note(f"k{index}@a/b.tsx", confidence=0.9 - index * 0.1))

        found = await notes.search(_ROOT, target_key="k@a/b.tsx", limit=5)

        assert len(found) == 5

    async def test_empty_target_key_uses_fallback_query(self) -> None:
        memory = FakeMemoryPort()

        await _notes(memory).search(_ROOT)

        assert memory.queries and memory.queries[0].strip()


class TestRecordFromSession:
    async def test_single_variant_writes_target_and_decision(self) -> None:
        memory = FakeMemoryPort()
        notes = _notes(memory)
        data: dict[str, Any] = {
            "target": {"name": "SubmitButton", "path": "src/ui/Button.tsx", "line": 12},
            "variant": {"title": "改配色并补状态"},
        }

        await notes.record_from_session(_ROOT, data)
        found = await notes.search(_ROOT, target_key="submitbutton@ui/button.tsx", limit=10)

        kinds = {note.kind for note in found}
        assert kinds == {"target", "decision"}, "单套输出不写 rejected_option"
        assert any("src/ui/Button.tsx:12" in note.value for note in found)
        assert any("改配色并补状态" in note.value for note in found)

    async def test_variants_without_selected_variant_writes_only_target(self) -> None:
        """多套候选但未选定（无 ``variant``）：只记 target，不把候选写成决策。"""
        memory = FakeMemoryPort()
        notes = _notes(memory)
        data: dict[str, Any] = {
            "target": {"name": "SubmitButton", "path": "src/ui/Button.tsx", "line": 12},
            "variants": [
                {"level": "A", "title": "只改配色"},
                {"level": "B", "title": "改配色并补状态"},
            ],
            "ranking": {"variant": "B"},
        }

        await notes.record_from_session(_ROOT, data)
        found = await notes.search(_ROOT, target_key="submitbutton@ui/button.tsx", limit=10)

        assert {note.kind for note in found} == {"target"}

    async def test_without_target_writes_nothing(self) -> None:
        memory = FakeMemoryPort()

        await _notes(memory).record_from_session(
            _ROOT, {"variants": [{"level": "A", "title": "x"}]}
        )

        assert memory.retained == []


class TestRecallStyle:
    async def test_reads_global_bank_and_skips_other_tags(self) -> None:
        from devprompt_ai.domain.memory.banks import GLOBAL_BANK

        memory = FakeMemoryPort()
        memory.entries[GLOBAL_BANK] = [
            MemoryHit(
                memory_id="g1",
                text="回答风格：常自由输入",
                tags=("note", "kind:preference", "key:style"),
            ),
            MemoryHit(memory_id="g2", text="闲聊", tags=("chat",)),
        ]

        found = await _notes(memory).recall_style()

        assert [note.value for note in found] == ["回答风格：常自由输入"]
        assert (found[0].kind, found[0].project_root) == ("preference", "")


async def test_archive_stale_is_engine_owned() -> None:
    """巩固/失效交给记忆引擎；适配器保留方法只为协议兼容。"""
    assert await _notes(FakeMemoryPort()).archive_stale(_ROOT) == 0
