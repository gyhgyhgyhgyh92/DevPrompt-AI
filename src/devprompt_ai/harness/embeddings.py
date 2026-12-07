"""OpenAI 兼容嵌入客户端（2026-12 RAG）。

只做三件事：批量调 ``/embeddings``、失败降级、向量归一化。检索链路把它当旁路：
任何失败返回 ``None``，调用方继续走词法检索，不阻断一轮对话。

外部端点由 ``EMBEDDING_BASE_URL`` / ``EMBEDDING_API_KEY`` / ``EMBEDDING_MODEL`` 配置；
缺任意一项时 ``available`` 为 False，上层自动跳过 RAG。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Sequence
from typing import Final

import httpx

from devprompt_ai.config import AppConfig

logger = logging.getLogger(__name__)

#: 失败后的短路窗口（秒）：与记忆适配器同口径，避免每轮白等连接超时。
COOLDOWN_SECONDS: Final = 60.0
#: 查询向量进程内缓存条数（按文本哈希）。
CACHE_CAPACITY: Final = 128
#: 单批失败后的重试次数（不含首次）。
MAX_RETRIES: Final = 2
#: 这些状态码重试也不会好，直接降级（401/403 是密钥问题，400/404 是配置问题）。
_NO_RETRY_STATUS: Final[frozenset[int]] = frozenset({400, 401, 403, 404})


def vector_literal(vec: Sequence[float]) -> str:
    """pgvector 文本输入：``[0.1,0.2,...]``，配合 ``$n::vector`` 强转。"""
    return json.dumps(list(vec), separators=(",", ":"))


def _normalize(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vec))
    if norm <= 0:
        return list(vec)
    return [value / norm for value in vec]


class EmbeddingClient:
    """异步嵌入客户端；构造零 I/O，首次调用才发请求。"""

    def __init__(
        self,
        cfg: AppConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = cfg.embedding_base_url.strip().rstrip("/")
        self._api_key = cfg.embedding_api_key.strip()
        self._model = cfg.embedding_model.strip()
        self._dim = max(0, int(cfg.embedding_dim or 0))
        self._batch_size = max(1, int(cfg.embedding_batch_size or 32))
        self._timeout = max(1.0, float(cfg.embedding_timeout or 30.0))
        self._semaphore = asyncio.Semaphore(2)
        self._cooldown_until = 0.0
        self._disabled = False
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    @property
    def available(self) -> bool:
        return bool(
            self._base_url
            and self._api_key
            and self._model
            and not self._disabled
            and not self._cooling_down()
        )

    @property
    def model(self) -> str:
        """当前模型名；向量行按它过滤，换模型不会混用旧向量。"""
        return self._model

    def _cooling_down(self) -> bool:
        return time.monotonic() < self._cooldown_until

    def _degrade(self, op: str, exc: BaseException) -> None:
        self._cooldown_until = time.monotonic() + COOLDOWN_SECONDS
        logger.warning(
            "rag.embedding_failed",
            extra={"op": op, "reason": type(exc).__name__},
        )

    def _endpoint(self) -> str:
        if self._base_url.endswith("/embeddings"):
            return self._base_url
        return f"{self._base_url}/embeddings"

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(self, texts: Sequence[str]) -> list[list[float]] | None:
        payload = {"model": self._model, "input": list(texts)}
        headers = {"Authorization": f"Bearer {self._api_key}"}
        error: BaseException | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                async with self._semaphore:
                    response = await self._http().post(
                        self._endpoint(), json=payload, headers=headers
                    )
                response.raise_for_status()
                rows = response.json().get("data") or []
                ordered = sorted(rows, key=lambda row: int(row.get("index", 0)))
                vectors = [list(map(float, row["embedding"])) for row in ordered]
                if len(vectors) != len(texts):
                    raise ValueError(f"embedding_count={len(vectors)} expected={len(texts)}")
                return vectors
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (401, 403):
                    # 密钥错误重试也不会好：本进程内直接禁用，避免每轮白跑。
                    self._disabled = True
                if exc.response.status_code in _NO_RETRY_STATUS:
                    self._degrade("embed", exc)
                    return None
                error = exc
            except Exception as exc:  # noqa: BLE001 - 旁路：任何异常都降级
                error = exc
            if attempt < MAX_RETRIES:
                await asyncio.sleep(0.5 * (2**attempt))
        assert error is not None
        self._degrade("embed", error)
        return None

    def _validate(self, vectors: list[list[float]]) -> list[list[float]] | None:
        if self._dim <= 0:
            return [_normalize(vec) for vec in vectors]
        for vec in vectors:
            if len(vec) != self._dim:
                logger.warning(
                    "rag.embedding_dim_mismatch",
                    extra={"expected": self._dim, "actual": len(vec)},
                )
                self._disabled = True
                return None
        return [_normalize(vec) for vec in vectors]

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]] | None:
        """批量嵌入；任一失败返回 ``None``（调用方按「本轮无向量」处理）。"""
        clean = [text.strip() for text in texts]
        if not self.available or not clean or any(not text for text in clean):
            return None
        output: list[list[float]] = []
        for start in range(0, len(clean), self._batch_size):
            batch = clean[start : start + self._batch_size]
            vectors = await self._request(batch)
            if vectors is None:
                return None
            validated = self._validate(vectors)
            if validated is None:
                return None
            output.extend(validated)
        return output

    async def embed_one(self, text: str) -> list[float] | None:
        """单条嵌入（带进程内 LRU）；查询向量每轮只算一次。"""
        clean = text.strip()
        if not clean or not self.available:
            return None
        key = hashlib.sha256(clean.encode("utf-8")).hexdigest()
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        vectors = await self.embed_texts([clean])
        if not vectors:
            return None
        vector = vectors[0]
        self._cache[key] = vector
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_CAPACITY:
            self._cache.popitem(last=False)
        return vector
