"""记忆层对外契约（2026-11-30）。

与 OpenClaw 的对应关系：``Origin`` 对应其 provenance 四分类，``SessionKind``
对应「哪些会话可以产出持久记忆」的门禁维度。写入方必须携带这两项，
缺失或未知一律按最保守的取值处理（见 ``gates``）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, runtime_checkable


class Origin(str, Enum):
    """记忆来源的可信级别（闭集，不做自由文本）。"""

    OWNER = "owner"  # 用户本人在可信渠道亲口说的
    AGENT = "agent"  # 模型从用户内容推导出来的
    UNTRUSTED = "untrusted"  # 来自网页/工具输出/他人发言等外部内容
    SYSTEM = "system"  # 运行时指令（心跳提示、定时任务前言）


class SessionKind(str, Enum):
    """产出记忆的会话类型；只有 INTERACTIVE 可以晋升长期层。"""

    INTERACTIVE = "interactive"
    CRON = "cron"
    HEARTBEAT = "heartbeat"
    SUBAGENT = "subagent"


@dataclass(frozen=True, slots=True)
class MemoryCandidate:
    """一条待晋升的候选记忆。

    ``score`` / ``recall_count`` / ``unique_queries`` 由巩固阶段统计得出：
    被反复召回、且被不同问法命中过的内容，才值得进入长期层。
    """

    text: str
    origin: Origin
    session_kind: SessionKind
    session_id: str = ""
    turn_index: int = 0
    score: float = 0.0
    recall_count: int = 0
    unique_queries: int = 0
    tags: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class MemoryHit:
    """一次召回结果。``memory_id`` 供模型引用，也供 ``forget`` 定点删除。"""

    memory_id: str
    text: str
    score: float = 0.0
    tags: tuple[str, ...] = field(default_factory=tuple)


@runtime_checkable
class MemoryPort(Protocol):
    """记忆端口：召回、写入、反思、遗忘。

    所有方法在存储不可用时**返回空值或 False，不抛异常**——记忆是增强，
    不能让存储故障吃掉一轮对话。
    """

    async def arecall(self, bank: str, query: str, *, max_tokens: int = 1200) -> list[MemoryHit]:
        """按语义召回；``bank`` 通常是项目作用域。"""
        ...

    async def aretain(
        self, bank: str, candidate: MemoryCandidate, *, tags: tuple[str, ...] = ()
    ) -> bool:
        """写入一条记忆；``False`` 表示被拒或失败。"""
        ...

    async def areflect(self, bank: str, query: str) -> str:
        """对已有记忆做一次主题归纳；返回纯文本，失败返回空串。"""
        ...

    async def aget(self, bank: str, memory_id: str) -> MemoryHit | None:
        """按 id 取单条记忆（供引用展开）；不存在或不可用返回 None。"""
        ...

    async def aforget(self, bank: str, *, session_id: str = "") -> int:
        """按来源会话删除记忆，返回删除条数。"""
        ...

    async def alist(self, bank: str, *, limit: int = 50, offset: int = 0) -> list[MemoryHit]:
        """按写入顺序列出有效记忆；供管理界面展示。"""
        ...

    async def ainvalidate(self, bank: str, memory_id: str) -> bool:
        """把一条记忆标记为失效（可逆，不物理删除）。"""
        ...
