"""模型目录持久化（PostgreSQL，2026-11-30）。

**为什么落库**：模型清单是刷新时拉来的网络数据，但「拉不到就清空」不可接受——
限流或端点抖动不该让用户失去已配好的模型。因此最近一次成功结果落库，
刷新失败时读它兜底（service 层把失败原因作为 ``warning`` 一起返回）。

表结构无密钥列：api_key 只在内存中用于请求。
"""

from __future__ import annotations

import json

import asyncpg

from devprompt_ai.domain.model_catalog.catalog import ModelCatalogItem
from devprompt_ai.memory.pg.schema import NOW_SQL, init_schema


def _row_to_items(payload: str | None) -> list[ModelCatalogItem]:
    """payload_json → 条目列表；损坏静默返回空（由上层回落静态表）。"""
    if not payload:
        return []
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    items: list[ModelCatalogItem] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        model_id = str(entry.get("model_id") or "").strip()
        if not model_id:
            continue
        window = entry.get("max_context_length")
        tiers = entry.get("context_window_tiers")
        efforts = entry.get("reasoning_efforts")
        items.append(
            ModelCatalogItem(
                model_id=model_id,
                label=str(entry.get("label") or model_id),
                max_context_length=window if isinstance(window, int) and window > 0 else None,
                context_window_tiers=tuple(
                    int(t) for t in (tiers if isinstance(tiers, list) else []) if isinstance(t, int)
                ),
                reasoning_efforts=tuple(
                    str(e) for e in (efforts if isinstance(efforts, list) else []) if str(e).strip()
                ),
                default_effort=str(entry.get("default_effort") or ""),
                source="remote" if entry.get("source") == "remote" else "static",
            )
        )
    return items


class PgModelCatalogStore:
    """模型目录快照的 PostgreSQL 实现（异步：原同步函数曾在事件循环里直调）。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        """兼容既有装配点：建表已收敛到 ``schema.init_schema``（幂等）。"""
        await init_schema(self._pool)

    async def read(
        self, provider_key: str, base_url: str
    ) -> tuple[list[ModelCatalogItem], str | None]:
        """读该厂商最近一次拉取结果。

        :returns: ``(条目列表, 拉取时间 ISO 串)``；**无记录时返回 ``([], None)``** 而非报错——
            「还没刷新过」是正常状态，不是故障。
        """
        row = await self._pool.fetchrow(
            "SELECT payload_json, fetched_at FROM model_catalog"
            " WHERE provider_key = $1 AND base_url = $2",
            provider_key,
            base_url,
        )
        if row is None:
            return [], None
        return _row_to_items(str(row["payload_json"])), str(row["fetched_at"])

    async def read_all(self) -> dict[tuple[str, str], tuple[list[ModelCatalogItem], str | None]]:
        """全量快照：装配时灌进进程内缓存，供同步调用方（窗口校验）读取。"""
        rows = await self._pool.fetch(
            "SELECT provider_key, base_url, payload_json, fetched_at FROM model_catalog"
        )
        return {
            (str(row["provider_key"]), str(row["base_url"])): (
                _row_to_items(str(row["payload_json"])),
                str(row["fetched_at"]),
            )
            for row in rows
        }

    async def write(self, provider_key: str, base_url: str, items: list[ModelCatalogItem]) -> str:
        """upsert 该厂商的目录快照，返回写入时间（ISO 串）。"""
        payload = json.dumps(
            [
                {
                    "model_id": item.model_id,
                    "label": item.label,
                    "max_context_length": item.max_context_length,
                    "context_window_tiers": list(item.context_window_tiers),
                    "reasoning_efforts": list(item.reasoning_efforts),
                    "default_effort": item.default_effort,
                    "source": item.source,
                }
                for item in items
            ],
            ensure_ascii=False,
        )
        fetched_at = await self._pool.fetchval(
            "INSERT INTO model_catalog (provider_key, base_url, payload_json)"
            " VALUES ($1, $2, $3)"
            " ON CONFLICT (provider_key, base_url) DO UPDATE SET"
            " payload_json = excluded.payload_json,"
            f" fetched_at = {NOW_SQL}"
            " RETURNING fetched_at",
            provider_key,
            base_url,
            payload,
        )
        return str(fetched_at or "")
