"""L2 项目记忆的 Hindsight 实现（2026-11-30）：``ProjectNoteStore`` → ``MemoryPort``。

语义变化（有意为之，不是降级）：
- 旧实现是 ``(project_root, kind, key)`` 主键 + 关键词打分；新实现交给语义召回，
  同义改写也能命中，但**不再保证 key 精确匹配优先**；
- 旧 ``archive_stale`` 靠 ``superseded_by`` 标记；Hindsight 的巩固/失效由引擎负责，
  这里恒返回 0（调用方无需改逻辑）；
- 每条 note 打 ``note`` 标签并保留 ``kind``/``key``，召回结果才能还原成 ``ProjectNote``。

自动级记忆（target/decision）不进晋升门禁：门禁衡量的是「被反复召回」，
自动记忆天然 score=0，它们留在日常层，由 dreaming 去重后再谈晋升。
"""

from __future__ import annotations

from typing import Any

from devprompt_ai.domain.memory.banks import GLOBAL_BANK, project_bank
from devprompt_ai.domain.memory.notes import normalize_key
from devprompt_ai.domain.memory.ports import (
    MemoryCandidate,
    MemoryHit,
    MemoryPort,
    Origin,
    SessionKind,
)
from devprompt_ai.domain.models import ProjectNote

#: 标记「这是项目记忆」的标签；召回时据此与普通对话记忆区分。
NOTE_TAG = "note"
#: 无 target 的轮次用它做检索词：让「项目级决策」也有机会被召回。
_FALLBACK_QUERY = "项目约定、技术选型与已定决策"
#: 全局桶只存回答风格，检索词固定；跨项目复用。
_STYLE_QUERY = "回答风格偏好"


def _tag(prefix: str, value: str) -> str:
    return f"{prefix}:{value}"


def _flag(tags: tuple[str, ...], prefix: str) -> str:
    for tag in tags:
        if tag.startswith(prefix):
            return tag[len(prefix) :]
    return ""


class MemoryProjectNotes:
    """``ProjectNoteStore`` 协议的记忆层实现（有损检索：文本 + 标签）。"""

    def __init__(
        self, memory: MemoryPort, *, max_tokens: int = 800, stats: Any | None = None
    ) -> None:
        self._memory = memory
        self._max_tokens = max_tokens
        #: 召回统计端口（PgRecallStats）；None 时只召回不记账。
        self._stats = stats

    async def upsert(self, note: ProjectNote) -> None:
        await self._memory.aretain(
            project_bank(note.project_root),
            MemoryCandidate(
                text=note.value,
                origin=Origin.AGENT,
                session_kind=SessionKind.INTERACTIVE,
                tags=(
                    NOTE_TAG,
                    _tag("kind", note.kind),
                    _tag("key", note.key),
                    _tag("confidence", f"{note.confidence:.2f}"),
                ),
            ),
            tags=(NOTE_TAG,),
        )

    async def record_from_session(self, project_root: str, data: dict[str, Any]) -> None:
        """本轮结束后写入 target / decision（自动级记忆）。"""
        target = data.get("target")
        if not isinstance(target, dict) or not target.get("name"):
            return
        key = normalize_key(str(target["name"]), str(target.get("path", "")))
        await self.upsert(
            ProjectNote(
                project_root=project_root,
                kind="target",
                key=key,
                value=f"{target['name']} 位于 {target.get('path', '')}:{target.get('line', 0)}",
                confidence=0.9,
                source="auto",
            )
        )
        variant = data.get("variant")
        if isinstance(variant, dict) and variant.get("title"):
            await self.upsert(
                ProjectNote(
                    project_root=project_root,
                    kind="decision",
                    key=key,
                    value=f"选定向：{variant['title']}",
                    confidence=0.7,
                    source="auto",
                )
            )

    async def search(
        self, project_root: str, *, target_key: str = "", limit: int = 5
    ) -> list[ProjectNote]:
        """语义召回；结果按 ``note`` 标签过滤，条数截到 ``limit``。"""
        bank = project_bank(project_root)
        query = target_key or _FALLBACK_QUERY
        hits = await self._memory.arecall(bank, query, max_tokens=self._max_tokens)
        await self._record(bank, query, hits, limit)
        return self._to_notes(project_root, hits, limit)

    async def recall_style(self, *, limit: int = 2, max_tokens: int = 200) -> list[ProjectNote]:
        """全局桶的回答风格（跨项目复用）；与项目记忆分两次召回，互不挤占。"""
        hits = await self._memory.arecall(GLOBAL_BANK, _STYLE_QUERY, max_tokens=max_tokens)
        await self._record(GLOBAL_BANK, _STYLE_QUERY, hits, limit)
        return self._to_notes("", hits, limit)

    async def _record(self, bank: str, query: str, hits: list[MemoryHit], limit: int) -> None:
        """只记真正会被注入的那几条（带 note 标签且在前 limit 内）。"""
        if self._stats is None:
            return
        injected = [hit.memory_id for hit in hits if NOTE_TAG in hit.tags][:limit]
        await self._stats.record(bank, query, injected)

    @staticmethod
    def _to_notes(project_root: str, hits: list[MemoryHit], limit: int) -> list[ProjectNote]:
        notes: list[ProjectNote] = []
        for hit in hits:
            if NOTE_TAG not in hit.tags:
                continue
            notes.append(
                ProjectNote(
                    project_root=project_root,
                    kind=_flag(hit.tags, "kind:") or "note",
                    key=_flag(hit.tags, "key:"),
                    value=hit.text,
                    confidence=hit.score,
                    source="memory",
                )
            )
            if len(notes) >= limit:
                break
        return notes

    async def archive_stale(
        self, project_root: str, *, max_age_days: int = 180, max_rows: int = 500
    ) -> int:
        """记忆引擎自行巩固/失效；保留方法只为协议兼容（恒 0）。"""
        return 0
