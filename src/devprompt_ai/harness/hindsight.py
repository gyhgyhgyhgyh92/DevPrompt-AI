"""Hindsight 记忆端口实现（2026-11-30）。

契约来源：``hindsight_client`` 1.3.0 的实测签名（见交接文档「记忆系统重构」）。
只用 bank 级 API（``aretain`` / ``arecall`` / ``areflect`` / ``alist_memories`` /
``acreate_bank`` / ``update_memory``），不用 ``HindsightClient.put/search/think``：
那个 ``agent_id`` 门面不暴露 ``metadata`` / ``tags`` / ``document_id``，
无法承载溯源四件套。

1.3.0 **没有单条记忆删除**：``aforget`` 用 ``update_memory(state='invalidated')``
做可逆失效——不进召回与巩固，但仍保留审计。``document_id`` 固定为
``session:<id>``，让一次会话写入的记忆可被精确枚举。

与 ``AgentMemoryReflection`` 同样的旁路约束：任何失败只告警并短路 60 秒，
绝不把异常抛给调用方——记忆是增强，不能让存储故障吃掉一轮对话。
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Final

from hindsight_client import Hindsight
from hindsight_client_api.models.update_memory_request import UpdateMemoryRequest

from devprompt_ai.domain.memory.ports import MemoryCandidate, MemoryHit
from devprompt_ai.observability.logging import emit_warning

#: 失败后的短路窗口（秒）：与 reflection 适配器同口径，避免每轮白等连接超时。
COOLDOWN_SECONDS: Final = 60.0
#: 遗忘时单页枚举条数（Hindsight 列表接口上限 100）。
FORGET_PAGE: Final = 100
#: 遗忘枚举的页数上限：防御性上限，避免异常分页导致无限循环。
FORGET_MAX_PAGES: Final = 20


def session_document_id(session_id: str) -> str | None:
    """会话内写入统一用这个 document_id 分组；空会话不分组。"""
    return f"session:{session_id}" if session_id else None


def _score_of(item: Any) -> float:
    scores = getattr(item, "scores", None)
    value = getattr(scores, "final", None)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


class HindsightMemory:
    """``MemoryPort`` 的 Hindsight 实现（bank 级 API，全异步）。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout_seconds: float = 30.0,
        client: Hindsight | None = None,  # 测试注入
    ) -> None:
        self._client = client or Hindsight(
            base_url=base_url, api_key=api_key, timeout=timeout_seconds
        )
        self._banks: set[str] = set()
        self._cooldown_until = 0.0

    async def aclose(self) -> None:
        """释放 HTTP 客户端；进程退出时由装配方调用。"""
        await self._client.aclose()  # type: ignore[no-untyped-call]

    # ---- 内部工具 ----

    def _cooling_down(self) -> bool:
        return time.monotonic() < self._cooldown_until

    def _degrade(self, op: str, exc: BaseException) -> None:
        self._cooldown_until = time.monotonic() + COOLDOWN_SECONDS
        emit_warning("memory.failed", op=op, reason=type(exc).__name__)

    async def _ensure_bank(self, bank: str) -> None:
        """建库是 create-or-update，进程内只调一次。"""
        if bank in self._banks:
            return
        await self._client.acreate_bank(bank)
        self._banks.add(bank)

    @staticmethod
    def _operation_id(bank: str, candidate: MemoryCandidate) -> str:
        """稳定 UUID：同一条候选重复写入时由服务端按 operation_id 去重。"""
        key = f"{bank}|{candidate.session_id}|{candidate.turn_index}|{candidate.text}"
        return str(uuid.uuid5(uuid.NAMESPACE_URL, key))

    # ---- 端口实现 ----

    async def arecall(self, bank: str, query: str, *, max_tokens: int = 1200) -> list[MemoryHit]:
        if not query.strip() or self._cooling_down():
            return []
        try:
            response = await self._client.arecall(bank, query, max_tokens=max_tokens)
        except Exception as exc:  # noqa: BLE001 - 旁路：任何异常都降级
            self._degrade("recall", exc)
            return []

        hits: list[MemoryHit] = []
        for item in response.results or ():
            text = (item.text or "").strip()
            if not text:
                continue
            hits.append(
                MemoryHit(
                    memory_id=item.id,
                    text=text,
                    score=_score_of(item),
                    tags=tuple(item.tags or ()),
                )
            )
        return hits

    async def aretain(
        self, bank: str, candidate: MemoryCandidate, *, tags: tuple[str, ...] = ()
    ) -> bool:
        if not candidate.text.strip() or self._cooling_down():
            return False
        try:
            await self._ensure_bank(bank)
            document = session_document_id(candidate.session_id)
            response = await self._client.aretain(
                bank,
                candidate.text,
                document_id=document,
                metadata={
                    "origin": candidate.origin.value,
                    "session_kind": candidate.session_kind.value,
                    "session_id": candidate.session_id,
                    "turn_index": str(candidate.turn_index),
                },
                tags=[*candidate.tags, *tags],
                # append 是「按 document 读改写」；无 document 的写入必须省略，
                # 否则服务端 400（update_mode='append' requires a document_id）。
                update_mode="append" if document else None,
                retain_async=True,
                operation_id=self._operation_id(bank, candidate),
            )
        except Exception as exc:  # noqa: BLE001 - 旁路：写入失败只告警
            self._degrade("retain", exc)
            return False
        return bool(getattr(response, "success", False))

    async def areflect(self, bank: str, query: str) -> str:
        if not query.strip() or self._cooling_down():
            return ""
        try:
            response = await self._client.areflect(bank, query)
        except Exception as exc:  # noqa: BLE001 - 旁路：反思失败返回空串
            self._degrade("reflect", exc)
            return ""
        return response.text or ""

    async def aget(self, bank: str, memory_id: str) -> MemoryHit | None:
        if not memory_id.strip() or self._cooling_down():
            return None
        try:
            item = await self._client.memory.get_memory(bank, memory_id)
        except Exception as exc:  # noqa: BLE001 - 旁路：单条读取失败按不存在处理
            self._degrade("get", exc)
            return None
        text = str(getattr(item, "text", "") or "").strip()
        if not text:
            return None
        return MemoryHit(
            memory_id=str(getattr(item, "id", memory_id)),
            text=text,
            tags=tuple(getattr(item, "tags", None) or ()),
        )

    async def alist(self, bank: str, *, limit: int = 50, offset: int = 0) -> list[MemoryHit]:
        if self._cooling_down():
            return []
        try:
            page = await self._client.alist_memories(bank, limit=limit, offset=offset)
        except Exception as exc:  # noqa: BLE001 - 旁路：列不出就当日志不可读
            self._degrade("list", exc)
            return []

        hits: list[MemoryHit] = []
        for item in page.items or ():
            text = (getattr(item, "text", "") or "").strip()
            # observation 是引擎从事实派生的观察项，不可失效（服务端 400），管理界面不展示
            if not text or getattr(item, "state", "") == "invalidated":
                continue
            if getattr(item, "fact_type", "") == "observation":
                continue
            hits.append(
                MemoryHit(
                    memory_id=str(getattr(item, "id", "")),
                    text=text,
                    tags=tuple(getattr(item, "tags", None) or ()),
                )
            )
        return hits

    async def ainvalidate(self, bank: str, memory_id: str) -> bool:
        if not memory_id.strip() or self._cooling_down():
            return False
        try:
            await self._client.memory.update_memory(
                bank, memory_id, UpdateMemoryRequest(state="invalidated", reason="user")
            )
        except Exception as exc:  # noqa: BLE001 - 旁路：删不掉只告警
            self._degrade("invalidate", exc)
            return False
        return True

    async def aforget(self, bank: str, *, session_id: str = "") -> int:
        document = session_document_id(session_id)
        if document is None or self._cooling_down():
            return 0

        invalidated = 0
        try:
            offset = 0
            for _ in range(FORGET_MAX_PAGES):
                page = await self._client.alist_memories(
                    bank, document_id=document, limit=FORGET_PAGE, offset=offset
                )
                items = page.items or ()
                for item in items:
                    if item.state == "invalidated":
                        continue
                    await self._client.memory.update_memory(
                        bank,
                        item.id,
                        UpdateMemoryRequest(state="invalidated", reason="forget"),
                    )
                    invalidated += 1
                offset += len(items)
                if len(items) < FORGET_PAGE:
                    break
        except Exception as exc:  # noqa: BLE001 - 旁路：遗忘失败不影响对话
            self._degrade("forget", exc)
        return invalidated
